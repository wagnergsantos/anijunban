#!/usr/bin/env python3
"""Sincronizador de listas de anime entre AniList, MAL, Kitsu, Simkl e CSV."""

from __future__ import annotations

import argparse
import base64
import ctypes
import datetime
import getpass
import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from sync_common import (
    PROVIDERS, AnimeEntry, SyncContext, log, FETCHERS,
    normalize_entries, write_csv, read_csv,
    write_to_mal_api_v2, write_to_kitsu_api, write_to_anilist_api,
    write_to_simkl_api, item_nome, resolve_kitsu_user_id,
)


AUTH_LINKS = {
    "anilist": "https://anilist.co/settings/developer",
    "mal": "https://myanimelist.net/apiconfig",
    "kitsu": "https://kitsu.io/",
    "simkl": "https://simkl.com/settings/developer",
}


def print_auth_links() -> None:
    print("\nCredenciais dos provedores:\n")
    for provider, url in AUTH_LINKS.items():
        print(f"  {provider.upper():10} -> {url}")
    print("\nAutenticação interativa nesta versão:")
    print("  simkl  : fluxo oficial Device / PIN (AUTH V2), com armazenamento do token.")
    print("  anilist: fluxo oficial OAuth PIN; o token é copiado do navegador para o terminal.")
    print("  mal    : OAuth 2.0 + PKCE (callback local). Requer MAL_CLIENT_ID.")
    print("  kitsu  : OAuth password grant oficial do Kitsu. Solicita senha no terminal.")


def _post_form(url: str, values: dict[str, str], timeout: int = 30) -> dict[str, Any]:
    data = urllib.parse.urlencode(values, quote_via=urllib.parse.quote).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "User-Agent": "AniJunbanSync/1.1",
    }, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw)
        except json.JSONDecodeError:
            detail = raw
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    return json.loads(raw) if raw else {}


def _dpapi_transform(data: bytes, decrypt: bool = False) -> bytes:
    """Protege/desprotege bytes com Windows DPAPI (escopo do usuário logado)."""
    if os.name != "nt":
        raise RuntimeError("O cofre local desta versão usa Windows DPAPI e só pode ser aberto no Windows.")

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", ctypes.c_uint), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    blob_ptr = ctypes.POINTER(DATA_BLOB)
    crypt32.CryptProtectData.argtypes = [blob_ptr, ctypes.c_wchar_p, blob_ptr, ctypes.c_void_p,
                                         ctypes.c_void_p, ctypes.c_uint, blob_ptr]
    crypt32.CryptProtectData.restype = ctypes.c_int
    crypt32.CryptUnprotectData.argtypes = [blob_ptr, ctypes.POINTER(ctypes.c_wchar_p), blob_ptr,
                                           ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, blob_ptr]
    crypt32.CryptUnprotectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = DATA_BLOB()
    if decrypt:
        ok = crypt32.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(target))
    else:
        ok = crypt32.CryptProtectData(ctypes.byref(source), "AniJunbanSync tokens", None, None, None, 0, ctypes.byref(target))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


def _token_store_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    folder = Path(base) / "AniJunbanSync"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "tokens.dat"


def load_token_store() -> dict[str, dict[str, Any]]:
    path = _token_store_path()
    if not path.exists():
        return {}
    try:
        encrypted = base64.b64decode(path.read_bytes())
        raw = _dpapi_transform(encrypted, decrypt=True)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        raise RuntimeError(f"Não foi possível abrir o cofre local de tokens ({path}): {exc}") from exc


def save_token_store(store: dict[str, dict[str, Any]]) -> None:
    path = _token_store_path()
    raw = json.dumps(store, ensure_ascii=False).encode("utf-8")
    encrypted = _dpapi_transform(raw, decrypt=False)
    path.write_bytes(base64.b64encode(encrypted))


def _simkl_refresh(record: dict[str, Any], client_id: str) -> dict[str, Any]:
    refresh_token = str(record.get("refresh_token") or "")
    if not refresh_token:
        raise RuntimeError("Token Simkl expirado e sem refresh_token. Execute --auth simkl.")
    result = _post_form("https://api.simkl.com/oauth2/token", {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "refresh_token": refresh_token,
    })
    result["expires_at"] = int(time.time()) + int(result.get("expires_in", 604800))
    return result


def authenticate_simkl() -> dict[str, Any]:
    client_id = os.environ.get("SIMKL_CLIENT_ID", "").strip()
    if not client_id:
        raise RuntimeError("Defina a variável de ambiente SIMKL_CLIENT_ID com o Client ID de uma aplicação Simkl AUTH V2.")
    device = _post_form("https://api.simkl.com/oauth2/device", {
        "client_id": client_id,
        "scope": "media:read media:write",
    })
    device_code = device.get("device_code")
    if not device_code:
        raise RuntimeError(f"Resposta inesperada ao iniciar autenticação Simkl: {device}")
    verification = device.get("verification_uri_complete") or device.get("verification_uri") or "https://simkl.com/pin"
    print("\n=== Autorizar Simkl ===")
    print(f"Abra este endereço e aprove o acesso:\n{verification}")
    if device.get("user_code"):
        print(f"Código: {device['user_code']}")
    try:
        webbrowser.open(verification)
    except Exception:
        pass
    print("Aguardando aprovação no Simkl...")
    deadline = time.time() + int(device.get("expires_in", 900))
    interval = max(5, int(device.get("interval", 5)))
    while time.time() < deadline:
        time.sleep(interval)
        try:
            token = _post_form("https://api.simkl.com/oauth2/token", {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": client_id,
                "device_code": device_code,
            })
            if token.get("access_token"):
                token["expires_at"] = int(time.time()) + int(token.get("expires_in", 604800))
                if "media:write" not in str(token.get("scope", "")):
                    raise RuntimeError("Simkl concedeu apenas leitura. Refaça a autorização com os escopos media:read media:write.")
                print("Autenticação Simkl concluída.")
                return token
            raise RuntimeError(f"Resposta inesperada do token Simkl: {token}")
        except RuntimeError as exc:
            message = str(exc)
            if "authorization_pending" in message:
                continue
            if "slow_down" in message:
                interval += 5
                continue
            raise
    raise TimeoutError("O código de autorização Simkl expirou. Execute --auth simkl novamente.")


def authenticate_anilist() -> dict[str, Any]:
    client_id = os.environ.get("ANILIST_CLIENT_ID", "").strip()
    if not client_id:
        raise RuntimeError("Defina ANILIST_CLIENT_ID com o Client ID de uma aplicação AniList.")
    redirect_uri = "https://anilist.co/api/v2/oauth/pin"
    url = "https://anilist.co/api/v2/oauth/authorize?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "token"
    })
    print("\n=== Autorizar AniList ===")
    print("O navegador abrirá a página oficial de autorização. Depois de aprovar, copie o access_token exibido na URL de retorno.")
    print(url)
    webbrowser.open(url)
    pasted = input("Cole aqui o access_token (ou a URL completa de retorno): ").strip()
    if "access_token=" in pasted:
        pasted = urllib.parse.parse_qs(urllib.parse.urlparse(pasted).fragment).get("access_token", [""])[0]
    if not pasted or " " in pasted:
        raise RuntimeError("Access token AniList não foi informado corretamente.")
    return {"access_token": pasted, "expires_at": int(time.time()) + 365 * 86400}



def _token_expiry(record: dict[str, Any]) -> dict[str, Any]:
    """Normaliza a expiração para facilitar renovação posterior."""
    if record.get("expires_in") and not record.get("expires_at"):
        created = int(record.get("created_at") or time.time())
        record["expires_at"] = created + int(record["expires_in"])
    return record


def authenticate_kitsu(username: str) -> dict[str, Any]:
    """Autentica no Kitsu anime tracker (kitsu.io), não no produto CGWire."""
    if not username:
        username = input("E-mail ou usuário (slug) do Kitsu: ").strip()
    if not username:
        raise RuntimeError("Informe o e-mail ou slug da conta Kitsu.")
    password = getpass.getpass(f"Senha da conta Kitsu ({username}): ")
    if not password:
        raise RuntimeError("Senha Kitsu não informada.")
    result = _post_form("https://kitsu.io/api/oauth/token", {
        "grant_type": "password",
        "username": username,
        "password": password,
    })
    if not result.get("access_token"):
        raise RuntimeError(f"Resposta inesperada do Kitsu ao autenticar: {result}")
    return _token_expiry(result)


def authenticate_mal() -> dict[str, Any]:
    """OAuth2 Authorization Code + PKCE (plain), conforme suporte do MAL."""
    client_id = os.environ.get("MAL_CLIENT_ID", "").strip()
    client_secret = os.environ.get("MAL_CLIENT_SECRET", "").strip()
    redirect_uri = os.environ.get("MAL_REDIRECT_URI", "http://localhost:8765/callback").strip()
    if not client_id:
        raise RuntimeError("Defina MAL_CLIENT_ID com o Client ID da aplicação criada em https://myanimelist.net/apiconfig.")
    parsed = urllib.parse.urlparse(redirect_uri)
    if parsed.scheme != "http" or parsed.hostname not in ("localhost", "127.0.0.1") or not parsed.port:
        raise RuntimeError("MAL_REDIRECT_URI deve ser um callback local HTTP, por exemplo http://localhost:8765/callback.")

    verifier = secrets.token_urlsafe(64)[:96]
    state = secrets.token_urlsafe(24)
    callback: dict[str, str] = {}

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - assinatura exigida pelo servidor HTTP
            parsed_callback = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed_callback.query)
            if parsed_callback.path != (parsed.path or "/") or params.get("state", [""])[0] != state:
                self.send_response(400)
                self.end_headers()
                self.wfile.write("Callback inválido. Você pode fechar esta janela.".encode("utf-8"))
                return
            callback["code"] = params.get("code", [""])[0]
            callback["error"] = params.get("error", [""])[0]
            self.send_response(200 if callback["code"] else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            message = "Autorização recebida. Você pode fechar esta janela e voltar ao terminal." if callback["code"] else "A autorização foi recusada. Volte ao terminal."
            self.wfile.write(f"<html><body>{message}</body></html>".encode("utf-8"))

        def log_message(self, format, *args):
            return

    try:
        server = HTTPServer((parsed.hostname, parsed.port), CallbackHandler)
    except OSError as exc:
        raise RuntimeError(f"Não foi possível iniciar o callback MAL em {parsed.hostname}:{parsed.port}: {exc}") from exc
    query = {
        "response_type": "code",
        "client_id": client_id,
        "state": state,
        "redirect_uri": redirect_uri,
        "code_challenge": verifier,
        "code_challenge_method": "plain",
    }
    auth_url = "https://myanimelist.net/v1/oauth2/authorize?" + urllib.parse.urlencode(query)
    print("\n=== Autorizar MyAnimeList ===")
    print("O navegador será aberto. Entre na sua conta MAL e autorize o AniJunban Sync.")
    print(f"Callback cadastrado na aplicação: {redirect_uri}")
    webbrowser.open(auth_url)
    print("Aguardando retorno do MyAnimeList...")
    deadline = time.monotonic() + 180
    server.timeout = 1
    try:
        while not callback and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if callback.get("error"):
        raise RuntimeError(f"Autorização MAL recusada: {callback['error']}")
    code = callback.get("code", "")
    if not code:
        raise TimeoutError("O callback do MAL não foi recebido. Verifique a URL de redirecionamento e tente novamente.")
    form = {
        "client_id": client_id,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
    }
    if client_secret:
        form["client_secret"] = client_secret
    token = _post_form("https://myanimelist.net/v1/oauth2/token", form)
    if not token.get("access_token"):
        raise RuntimeError(f"Resposta inesperada do MAL ao trocar o código por token: {token}")
    print("Autenticação MAL concluída.")
    return _token_expiry(token)


def _refresh_oauth(provider: str, record: dict[str, Any]) -> dict[str, Any]:
    refresh_token = str(record.get("refresh_token") or "")
    if not refresh_token:
        raise RuntimeError(f"Token {provider.upper()} expirado e sem refresh_token. Execute --reauth {provider}.")
    if provider == "mal":
        form = {
            "client_id": os.environ.get("MAL_CLIENT_ID", "").strip(),
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }
        secret = os.environ.get("MAL_CLIENT_SECRET", "").strip()
        if secret:
            form["client_secret"] = secret
        result = _post_form("https://myanimelist.net/v1/oauth2/token", form)
    elif provider == "kitsu":
        result = _post_form("https://kitsu.io/api/oauth/token", {
            "grant_type": "refresh_token", "refresh_token": refresh_token,
        })
    else:
        return record
    if not result.get("access_token"):
        raise RuntimeError(f"Não foi possível renovar o token {provider.upper()}: {result}")
    return _token_expiry(result)

def get_access_tokens(providers: set[str], explicit_auth: set[str], supplied: dict[str, str], users: dict[str, str] | None = None) -> dict[str, str]:
    store = load_token_store()
    users = users or {}
    tokens: dict[str, str] = dict(supplied)
    for provider in providers:
        if provider in explicit_auth:
            if provider == "simkl":
                record = authenticate_simkl()
            elif provider == "anilist":
                record = authenticate_anilist()
            elif provider == "mal":
                record = authenticate_mal()
            elif provider == "kitsu":
                record = authenticate_kitsu(users.get("kitsu", ""))
            else:
                raise RuntimeError(f"Autenticação interativa não implementada para {provider}.")
            store[provider] = record
            tokens[provider] = str(record.get("access_token") or "")
            continue
        if provider in tokens and tokens[provider]:
            continue
        record = store.get(provider) or {}
        if provider in ("mal", "kitsu") and record:
            expires_at = int(record.get("expires_at") or 0)
            if expires_at and expires_at <= int(time.time()) + 120:
                record = _refresh_oauth(provider, record)
                store[provider] = record
            tokens[provider] = str(record.get("access_token") or "")
        elif provider == "simkl" and record:
            client_id = os.environ.get("SIMKL_CLIENT_ID", "").strip()
            expires_at = int(record.get("expires_at") or 0)
            if expires_at and expires_at <= int(time.time()) + 60:
                record = _simkl_refresh(record, client_id)
                store[provider] = record
            tokens[provider] = str(record.get("access_token") or "")
        elif record:
            tokens[provider] = str(record.get("access_token") or "")
    if store:
        save_token_store(store)
    return tokens


def parse_kv_list(values: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for value in values or []:
        if "=" not in value:
            raise SystemExit(f"Formato inválido (espera PROVIDER=VALOR): {value}")
        key, val = value.split("=", 1)
        out[key.strip().lower()] = val.strip()
    return out


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Sincroniza listas de anime entre provedores.")
    parser.add_argument("--origin", required=False, default="", help="Origem no formato PROVIDER:USERNAME.")
    parser.add_argument("--dest", action="append", default=[], help="Destino (repita). PROVIDER:USERNAME ou csv:CAMINHO.")
    parser.add_argument("--users", action="append", default=[], help="PROVIDER=USERNAME.")
    parser.add_argument("--tokens", action="append", default=[], help="PROVIDER=TOKEN (sobrescreve token salvo).")
    parser.add_argument("--auth", action="append", default=[], metavar="PROVIDER", help="Autentica interativamente antes de sincronizar; pode repetir.")
    parser.add_argument("--reauth", action="append", default=[], metavar="PROVIDER", help="Força nova autenticação e substitui o token salvo.")
    parser.add_argument("--policy", default="origin-wins", choices=("origin-wins", "dest-wins", "newest", "merge"))
    parser.add_argument("--diff-only", action="store_true", help="Apenas mostra diferenças, não grava.")
    parser.add_argument("--dry-run", action="store_true", help="Simula gravações.")
    parser.add_argument("--report", default="", help="Caminho do relatório JSON.")
    parser.add_argument("--verbose", action="store_true", help="Log detalhado.")
    parser.add_argument("--no-merge", action="store_true", help="Desativa mescla de duplicatas na origem.")
    parser.add_argument("--auth-links", action="store_true", help="Mostra onde configurar credenciais.")
    return parser


def parse_provider_user(value: str) -> tuple[str, str]:
    if ":" not in value:
        raise SystemExit(f"Formato invalido (espera PROVIDER:USER): {value}")
    provider, user = value.split(":", 1)
    provider = provider.strip().lower()
    user = user.strip()
    if provider not in PROVIDERS:
        raise SystemExit(f"Provedor nao suportado: {provider}. Use um de {PROVIDERS}")
    return provider, user


def fetch_origin(provider: str, username: str, tokens: dict[str, str], ctx: SyncContext) -> list[AnimeEntry]:
    fetcher = FETCHERS[provider]
    token = tokens.get(provider, "")
    entries = fetcher(username, ctx, token)
    if not ctx.no_merge:
        entries = normalize_entries(entries)
    return entries


def fetch_dest(provider: str, username: str, tokens: dict[str, str], ctx: SyncContext) -> list[AnimeEntry]:
    """Busca a lista atual do destino (quando suportado) para diff."""
    if provider not in FETCHERS:
        return []
    return FETCHERS[provider](username, ctx, tokens.get(provider, ""))


def diff_entries(origin: list[AnimeEntry], dest: list[AnimeEntry], policy: str) -> dict[str, list[dict[str, Any]]]:
    """Compara origin vs dest por chave. Retorna categorias de mudanca."""
    o_by_key = {e.key(): e for e in origin if e.key()}
    d_by_key = {e.key(): e for e in dest if e.key()}

    to_add: list[dict[str, Any]] = []
    to_update: list[dict[str, Any]] = []
    to_remove: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []

    for key, oe in o_by_key.items():
        de = d_by_key.get(key)
        if de is None:
            to_add.append({"key": key, "entry": asdict(oe), "reason": "nao-existe-no-destino"})
        else:
            changed = _entries_differ(oe, de)
            if not changed:
                unchanged.append({"key": key, "entry": asdict(oe)})
            else:
                winner = _choose_winner(oe, de, policy, changed)
                to_update.append({
                    "key": key,
                    "origin": asdict(oe),
                    "dest": asdict(de),
                    "winner": winner,
                    "changed_fields": changed,
                })

    for key in d_by_key:
        if key not in o_by_key:
            if policy in ("origin-wins", "merge"):
                to_remove.append({"key": key, "entry": asdict(d_by_key[key]), "reason": "nao-existe-na-origem"})
            else:
                # dest-wins / newest: mantem o que esta no destino
                unchanged.append({"key": key, "entry": asdict(d_by_key[key]), "preserved": True})

    return {
        "add": to_add,
        "update": to_update,
        "remove": to_remove,
        "unchanged": unchanged,
    }


def _entries_differ(a: AnimeEntry, b: AnimeEntry) -> list[str]:
    fields = ("nome", "score", "status", "watched_episodes", "total_episodes",
              "start_date", "finish_date", "notes", "times_watched", "rewatching")
    changed = []
    for f in fields:
        if str(getattr(a, f) or "") != str(getattr(b, f) or ""):
            changed.append(f)
    return changed


def _choose_winner(origin: AnimeEntry, dest: AnimeEntry, policy: str, changed: list[str]) -> str:
    if policy == "dest-wins":
        return "dest"
    if policy == "newest":
        # Sem timestamp confiavel nas entradas cruas; mantem origem como padrao seguro.
        return "origin"
    if policy == "merge":
        return "origin"  # mescla campos na aplicacao
    return "origin"


def asdict(e: AnimeEntry) -> dict[str, Any]:
    return {
        "source": e.source, "id": e.id, "mal_id": e.mal_id, "nome": e.nome,
        "score": e.score, "status": e.status, "watched_episodes": e.watched_episodes,
        "total_episodes": e.total_episodes, "start_date": e.start_date,
        "finish_date": e.finish_date, "notes": e.notes, "times_watched": e.times_watched,
        "rewatching": e.rewatching, "extra": e.extra,
    }


def apply_changes(destinations: list[tuple[str, str]], diffs: dict[str, dict[str, list[dict[str, Any]]]],
                  tokens: dict[str, str], ctx: SyncContext) -> dict[str, dict[str, int]]:
    """Aplica o diff específico de cada destino (nunca mistura destinos)."""
    results: dict[str, dict[str, int]] = {}
    for provider, username in destinations:
        key = f"{provider}:{username}"
        diff = diffs[key]
        stats = {"add": 0, "update": 0, "remove": 0, "skip": 0, "fail": 0}
        results[key] = stats
        if ctx.dry_run or ctx.diff_only:
            log(ctx, f"[dry-run] ignorando gravação em {key}.")
            continue

        if provider == "csv":
            path = username
            existing = read_csv(path) if os.path.exists(path) else []
            existing_by_key = {entry.key(): entry for entry in existing if entry.key()}
            for change in diff["add"]:
                existing_by_key[change["key"]] = AnimeEntry(**change["entry"])
                stats["add"] += 1
            for change in diff["update"]:
                winner = change["winner"]
                existing_by_key[change["key"]] = AnimeEntry(**(change["origin"] if winner == "origin" else change["dest"]))
                stats["update"] += 1
            for change in diff["remove"]:
                existing_by_key.pop(change["key"], None)
                stats["remove"] += 1
            final = list(existing_by_key.values())
            write_csv(final, path)
            log(ctx, f"CSV gravado: {path} ({len(final)} entradas).", "ok")
            continue

        entries_add = [AnimeEntry(**change["entry"]) for change in diff["add"]]
        entries_update = [AnimeEntry(**change["origin"]) for change in diff["update"] if change["winner"] == "origin"]
        entries = entries_add + entries_update
        if provider == "mal":
            result = write_to_mal_api_v2(entries, tokens.get("mal", ""), ctx)
        elif provider == "kitsu":
            kitsu_user_id = resolve_kitsu_user_id(username, tokens.get("kitsu", ""), ctx)
            result = write_to_kitsu_api(entries, tokens.get("kitsu", ""), kitsu_user_id, ctx)
        elif provider == "anilist":
            result = write_to_anilist_api(entries, tokens.get("anilist", ""), ctx)
        elif provider == "simkl":
            result = write_to_simkl_api(entries, tokens.get("simkl", ""), ctx)
        else:
            log(ctx, f"Destino não implementado para gravação automática: {key}", "warn")
            continue

        stats["add"] = min(len(entries_add), result.get("ok", 0))
        stats["update"] = max(0, result.get("ok", 0) - stats["add"])
        stats["skip"] += result.get("skipped", 0)
        stats["fail"] += result.get("fail", 0)
        if diff["remove"]:
            log(ctx, f"{provider}: {len(diff['remove'])} remoções não foram aplicadas automaticamente (modo seguro).", "warn")
            stats["skip"] += len(diff["remove"])
    return results


def print_diff(diff: dict[str, list[dict[str, Any]]]) -> None:
    print("\n=== Diferencas encontradas ===")
    print(f"  Adicionar ao destino : {len(diff['add'])}")
    print(f"  Atualizar no destino : {len(diff['update'])}")
    print(f"  Remover do destino   : {len(diff['remove'])}")
    print(f"  Inalterados          : {len(diff['unchanged'])}")
    for c in diff["add"][:20]:
        e = c["entry"]
        print(f"  [+] {e['nome'] or e['id'] or e['mal_id']} ({c['reason']})")
    for c in diff["update"][:20]:
        print(f"  [~] {c['origin']['nome'] or c['origin']['id']} -> {c['changed_fields']}")
    if len(diff["add"]) > 20 or len(diff["update"]) > 20:
        print("  ... (truncado)")


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.auth_links:
        print_auth_links()
        return 0
    if not args.origin:
        parser.error("--origin é obrigatório (use PROVIDER:USERNAME).")

    ctx = SyncContext(dry_run=args.dry_run, verbose=args.verbose, no_merge=args.no_merge,
                      diff_only=args.diff_only)
    supplied_tokens = parse_kv_list(args.tokens)
    users = parse_kv_list(args.users)
    o_provider, o_user = parse_provider_user(args.origin)
    if o_user and o_provider not in users:
        users[o_provider] = o_user

    destinations: list[tuple[str, str]] = []
    for destination in args.dest:
        if destination.startswith("csv:"):
            destinations.append(("csv", destination[4:]))
        else:
            provider, username = parse_provider_user(destination)
            if username and provider not in users:
                users[provider] = username
            destinations.append((provider, username))

    active_providers = {o_provider} | {provider for provider, _ in destinations if provider != "csv"}
    requested_auth = {value.strip().lower() for value in (args.auth + args.reauth) if value.strip()}
    invalid_auth = requested_auth - set(PROVIDERS)
    if invalid_auth:
        parser.error(f"Provedor inválido em --auth: {', '.join(sorted(invalid_auth))}. Opções: {', '.join(PROVIDERS)}")
    unused_auth = requested_auth - active_providers
    if unused_auth:
        parser.error(f"--auth informado para provedor que não participa desta execução: {', '.join(sorted(unused_auth))}")
    tokens = get_access_tokens(active_providers, requested_auth, supplied_tokens, users)

    log(ctx, f"Origem: {o_provider}:{o_user}")
    origin = fetch_origin(o_provider, o_user, tokens, ctx)
    log(ctx, f"Total origem (após merge): {len(origin)}", "ok")

    if args.diff_only and not destinations:
        print(json.dumps([asdict(entry) for entry in origin], ensure_ascii=False, indent=2))
        return 0
    if not destinations:
        parser.error("Informe ao menos um --dest ou use --diff-only para exportar a origem.")

    diffs_by_destination: dict[str, dict[str, list[dict[str, Any]]]] = {}
    aggregate: dict[str, list[dict[str, Any]]] = {"add": [], "update": [], "remove": [], "unchanged": []}
    for provider, username in destinations:
        key = f"{provider}:{username}"
        if provider == "csv":
            existing = read_csv(username) if os.path.exists(username) else []
        else:
            existing = fetch_dest(provider, username, tokens, ctx)
        diff = diff_entries(origin, existing, args.policy)
        diffs_by_destination[key] = diff
        for category in aggregate:
            aggregate[category].extend(diff[category])
        print(f"\n--- Destino: {key} ---")
        print_diff(diff)

    if args.diff_only:
        print("\nModo diff-only: nenhuma gravação realizada.")
        if args.report:
            with open(args.report, "w", encoding="utf-8") as report_file:
                json.dump({"by_destination": diffs_by_destination, "aggregate": aggregate}, report_file, ensure_ascii=False, indent=2)
            print(f"Relatório gravado: {args.report}")
        return 0

    results = apply_changes(destinations, diffs_by_destination, tokens, ctx)
    report = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "origin": {"provider": o_provider, "username": o_user, "count": len(origin)},
        "policy": args.policy,
        "dry_run": args.dry_run,
        "diff": {category: len(aggregate[category]) for category in aggregate},
        "by_destination": diffs_by_destination,
        "results": results,
    }
    if args.report:
        with open(args.report, "w", encoding="utf-8") as report_file:
            json.dump(report, report_file, ensure_ascii=False, indent=2)
        print(f"\nRelatório gravado: {args.report}")

    print("\n=== Sincronização concluída ===")
    for key, stats in results.items():
        print(f"  {key}: add={stats['add']} update={stats['update']} remove={stats['remove']} skip={stats['skip']} fail={stats['fail']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
