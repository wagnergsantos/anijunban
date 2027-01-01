#!/usr/bin/env python3
"""
Camada compartilhada do sincronizador de listas de animes.
Define modelos, fetchers por provedor, normaliza um esquema comum
e escritores para cada destino suportado.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import gzip
import io
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, asdict
from typing import Any, Callable

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROVIDERS = ("anilist", "mal", "kitsu", "simkl")
STATUS_ORDER = ["watching", "completed", "on_hold", "dropped", "plan_to_watch"]

STATUS_MAP_ANILIST = {
    "CURRENT": "watching",
    "COMPLETED": "completed",
    "PAUSED": "on_hold",
    "DROPPED": "dropped",
    "PLANNING": "plan_to_watch",
    "REPEATING": "rewatching",
}

STATUS_MAP_MAL = {
    1: "watching",
    2: "completed",
    3: "on_hold",
    4: "dropped",
    6: "plan_to_watch",
}

STATUS_MAP_KITSU = {
    "current": "watching",
    "completed": "completed",
    "on_hold": "on_hold",
    "dropped": "dropped",
    "planned": "plan_to_watch",
}

STATUS_MAP_SIMKL = {
    "watching": "watching",
    "completed": "completed",
    "hold": "on_hold",
    "dropped": "dropped",
    "notinteresting": "dropped",
    "plantowatch": "plan_to_watch",
}

STATUS_MAP_MAL_XML = {
    "watching": "Watching",
    "completed": "Completed",
    "on_hold": "On-Hold",
    "dropped": "Dropped",
    "plan_to_watch": "Plan to Watch",
}

SUBTYPE_MAP_KITSU_TO_MAL = {
    "tv": "TV",
    "movie": "Movie",
    "ova": "OVA",
    "ona": "ONA",
    "special": "Special",
    "music": "Music",
}


@dataclass
class AnimeEntry:
    """Esquema comum usado pelo sincronizador."""

    source: str
    id: str = ""
    mal_id: str = ""
    nome: str = ""
    score: str = ""
    status: str = ""
    watched_episodes: str = "0"
    total_episodes: str = "0"
    start_date: str = "0000-00-00"
    finish_date: str = "0000-00-00"
    notes: str = ""
    times_watched: str = "0"
    rewatching: str = "0"
    extra: dict[str, Any] = field(default_factory=dict)

    def key(self) -> str:
        """Chave de deduplica/merge: MAL id primeiro, depois nome."""
        return (self.mal_id or self.id or self.nome).strip().lower()

    def to_csv_row(self) -> dict[str, str]:
        return {
            "source": self.source,
            "id": self.id,
            "mal_id": self.mal_id,
            "nome": self.nome,
            "score": self.score,
            "status": self.status,
            "watched_episodes": self.watched_episodes,
            "total_episodes": self.total_episodes,
            "start_date": self.start_date,
            "finish_date": self.finish_date,
            "notes": self.notes,
            "times_watched": self.times_watched,
            "rewatching": self.rewatching,
        }

    @classmethod
    def from_csv_row(cls, row: dict[str, str]) -> "AnimeEntry":
        return cls(
            source=row.get("source", ""),
            id=row.get("id", ""),
            mal_id=row.get("mal_id", ""),
            nome=row.get("nome", ""),
            score=row.get("score", ""),
            status=row.get("status", ""),
            watched_episodes=row.get("watched_episodes", "0"),
            total_episodes=row.get("total_episodes", "0"),
            start_date=row.get("start_date", "0000-00-00"),
            finish_date=row.get("finish_date", "0000-00-00"),
            notes=row.get("notes", ""),
            times_watched=row.get("times_watched", "0"),
            rewatching=row.get("rewatching", "0"),
        )


@dataclass
class SyncContext:
    dry_run: bool = False
    verbose: bool = False
    timeout: int = 30
    retries: int = 3
    no_merge: bool = False
    diff_only: bool = False


def log(ctx: SyncContext, message: str, level: str = "info") -> None:
    if level == "debug" and not ctx.verbose:
        return
    prefix = {"info": "[*]", "ok": "[+]", "warn": "[!]", "err": "[!]", "debug": "[D]"}.get(
        level, "[*]"
    )
    print(f"{prefix} {message}")


def http_get(url: str, headers: dict[str, str] | None = None, ctx: SyncContext | None = None) -> Any:
    headers = dict(headers or {})
    headers.setdefault("User-Agent", "AniJunbanSync/1.0")
    headers.setdefault("Accept", "application/json")
    req = urllib.request.Request(url, headers=headers)
    last_error: Exception | None = None
    for attempt in range((ctx.retries if ctx else 3) + 1):
        try:
            with urllib.request.urlopen(req, timeout=(ctx.timeout if ctx else 30)) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < (ctx.retries if ctx else 3):
                wait = 2 * (attempt + 1)
                log(ctx, f"HTTP {e.code} em {url}. Tentando novamente em {wait}s...", "warn")
                time.sleep(wait)
                last_error = e
                continue
            raise
        except urllib.error.URLError as e:
            if attempt < (ctx.retries if ctx else 3):
                time.sleep(2)
                last_error = e
                continue
            raise
    if last_error:
        raise last_error
    return {}


def http_post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None, ctx: SyncContext | None = None) -> Any:
    headers = dict(headers or {})
    headers.setdefault("User-Agent", "AniJunbanSync/1.0")
    headers["Content-Type"] = "application/json"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    last_error: Exception | None = None
    for attempt in range((ctx.retries if ctx else 3) + 1):
        try:
            with urllib.request.urlopen(req, timeout=(ctx.timeout if ctx else 30)) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < (ctx.retries if ctx else 3):
                wait = 2 * (attempt + 1)
                log(ctx, f"HTTP {e.code} ao POST {url}. Tentando novamente em {wait}s...", "warn")
                time.sleep(wait)
                last_error = e
                continue
            raise
        except urllib.error.URLError as e:
            if attempt < (ctx.retries if ctx else 3):
                time.sleep(2)
                last_error = e
                continue
            raise
    if last_error:
        raise last_error
    return {}


# ---------------------------------------------------------------------------
# Fetchers por provedor (retornam lista[AnimeEntry])
# ---------------------------------------------------------------------------

def fetch_anilist(username: str, ctx: SyncContext) -> list[AnimeEntry]:
    log(ctx, f"Buscando AniList para '{username}'...")
    url = "https://graphql.anilist.co"
    query = """
    query ($userName: String) {
      MediaListCollection(userName: $userName, type: ANIME) {
        lists {
          name
          entries {
            score(format: POINT_10_DECIMAL)
            status
            media {
              id
              idMal
              title { romaji english native }
              episodes
              startDate { year month day }
              endDate { year month day }
            }
          }
        }
      }
    }
    """
    payload = json.dumps({"query": query, "variables": {"userName": username}}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "AniJunbanSync/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=ctx.timeout) as resp:
            res = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        log(ctx, f"Erro ao buscar AniList: {e}", "err")
        return []

    items: list[AnimeEntry] = []
    seen = set()
    lists = res.get("data", {}).get("MediaListCollection", {}).get("lists", [])
    for lst in lists:
        for entry in lst.get("entries", []):
            media = entry.get("media", {})
            anilist_id = media.get("id")
            if anilist_id in seen:
                continue
            seen.add(anilist_id)
            mal_id = media.get("idMal")
            title_obj = media.get("title", {})
            name = title_obj.get("romaji") or title_obj.get("english") or title_obj.get("native") or ""
            score = entry.get("score", 0)
            raw_status = entry.get("status", "")
            status = STATUS_MAP_ANILIST.get(raw_status, str(raw_status).lower())

            start = media.get("startDate") or {}
            end = media.get("endDate") or {}
            start_date = _format_anilist_date(start)
            finish_date = _format_anilist_date(end)

            items.append(
                AnimeEntry(
                    source="anilist",
                    id=str(anilist_id or ""),
                    mal_id=str(mal_id or ""),
                    nome=name,
                    score=str(score if score is not None else ""),
                    status=status,
                    watched_episodes="0",
                    total_episodes=str(media.get("episodes") or 0),
                    start_date=start_date,
                    finish_date=finish_date,
                )
            )
    log(ctx, f"AniList: {len(items)} animes encontrados.", "ok")
    return items


def _format_anilist_date(d: dict[str, Any] | None) -> str:
    if not d:
        return "0000-00-00"
    y, m, day = d.get("year"), d.get("month"), d.get("day")
    if y and m and day:
        return f"{int(y):04d}-{int(m):02d}-{int(day):02d}"
    return "0000-00-00"


def fetch_mal(username: str, ctx: SyncContext) -> list[AnimeEntry]:
    log(ctx, f"Buscando MyAnimeList para '{username}'...")
    items: list[AnimeEntry] = []
    offset = 0
    limit = 300
    while True:
        url = f"https://myanimelist.net/animelist/{urllib.parse.quote(username)}/load.json?offset={offset}&status=7"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=ctx.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            log(ctx, f"Erro ao buscar MAL (offset {offset}): {e}", "err")
            break
        if not data:
            break
        for row in data:
            mal_id = row.get("anime_id")
            name = row.get("anime_title", "")
            score = row.get("score", "")
            raw_status = row.get("status")
            status = STATUS_MAP_MAL.get(raw_status, str(raw_status) if raw_status is not None else "")
            items.append(
                AnimeEntry(
                    source="mal",
                    id=str(mal_id or ""),
                    mal_id=str(mal_id or ""),
                    nome=name,
                    score=str(score if score is not None else ""),
                    status=status,
                )
            )
        if len(data) < limit:
            break
        offset += len(data)
        time.sleep(0.5)
    log(ctx, f"MyAnimeList: {len(items)} animes encontrados.", "ok")
    return items


def resolve_kitsu_user_id(username: str, kitsu_token: str, ctx: SyncContext) -> str:
    """Resolve o slug/nome informado para o ID numérico exigido nas relações JSON:API."""
    headers = {"User-Agent": "AniJunbanSync/1.1", "Accept": "application/vnd.api+json"}
    if kitsu_token:
        headers["Authorization"] = f"Bearer {kitsu_token}"
    url = f"https://kitsu.io/api/edge/users?filter[name]={urllib.parse.quote(username)}"
    data = http_get(url, headers=headers, ctx=ctx)
    users = data.get("data", [])
    if not users:
        raise RuntimeError(f"Usuário Kitsu '{username}' não foi encontrado; não é possível resolver o ID da conta.")
    return str(users[0].get("id") or "")


def fetch_kitsu(username: str, kitsu_token: str = "", ctx: SyncContext | None = None) -> list[AnimeEntry]:
    ctx = ctx or SyncContext()
    log(ctx, f"Buscando Kitsu para '{username}'...")
    headers = {"User-Agent": "AniJunbanSync/1.0", "Accept": "application/vnd.api+json"}
    if kitsu_token:
        headers["Authorization"] = f"Bearer {kitsu_token}"

    user_url = f"https://kitsu.io/api/edge/users?filter[name]={urllib.parse.quote(username)}"
    try:
        user_data = http_get(user_url, headers=headers, ctx=ctx)
    except Exception as e:
        log(ctx, f"Erro ao buscar usuario Kitsu: {e}", "err")
        return []

    data = user_data.get("data", [])
    if not data:
        log(ctx, f"Usuario Kitsu '{username}' nao encontrado.", "err")
        return []

    user_id = data[0]["id"]
    items: list[AnimeEntry] = []
    url = (
        f"https://kitsu.io/api/edge/library-entries?"
        f"filter[userId]={user_id}&filter[kind]=anime&include=anime,anime.mappings&"
        f"page[limit]=500&sort=id"
    )
    while url:
        try:
            res = http_get(url, headers=headers, ctx=ctx)
        except Exception as e:
            log(ctx, f"Erro ao buscar biblioteca Kitsu: {e}", "err")
            break

        entries = res.get("data", [])
        included_list = res.get("included", [])
        included = {item["id"]: item for item in included_list if item.get("type") == "anime"}
        mappings = {item["id"]: item for item in included_list if item.get("type") == "mappings"}

        if not entries:
            break

        for entry in entries:
            attr = entry.get("attributes", {})
            rating = attr.get("ratingTwenty") or attr.get("rating")
            score = ""
            if rating:
                try:
                    score = str(float(rating) / 2.0)
                except ValueError:
                    score = str(rating)

            raw_status = attr.get("status", "")
            status = STATUS_MAP_KITSU.get(raw_status, str(raw_status).lower())

            anime_rel = entry.get("relationships", {}).get("anime", {}).get("data")
            kitsu_anime_id = anime_rel.get("id") if anime_rel else ""

            name = ""
            mal_id = ""
            if kitsu_anime_id and kitsu_anime_id in included:
                anime_obj = included[kitsu_anime_id]
                anime_attr = anime_obj.get("attributes", {})
                titles = anime_attr.get("titles", {})
                name = (
                    anime_attr.get("canonicalTitle")
                    or titles.get("en")
                    or titles.get("en_jp")
                    or titles.get("ja_jp")
                    or ""
                )
                mapping_rels = (
                    anime_obj.get("relationships", {}).get("mappings", {}).get("data", [])
                )
                for m_ref in mapping_rels:
                    m_obj = mappings.get(str(m_ref.get("id", "")), {})
                    m_attr = m_obj.get("attributes", {})
                    if m_attr.get("externalSite") == "myanimelist/anime" and m_attr.get("externalId"):
                        mal_id = str(m_attr["externalId"])
                        break

            items.append(
                AnimeEntry(
                    source="kitsu",
                    id=str(kitsu_anime_id or entry.get("id", "")),
                    mal_id=mal_id,
                    nome=name,
                    score=score,
                    status=status,
                    watched_episodes=str(attr.get("progress") or 0),
                    notes=attr.get("notes") or "",
                    times_watched=str(attr.get("reconsumeCount") or 0),
                    rewatching="1" if attr.get("reconsuming") else "0",
                    start_date=attr.get("startedAt") or "0000-00-00",
                    finish_date=attr.get("finishedAt") or "0000-00-00",
                )
            )

        url = res.get("links", {}).get("next")
        time.sleep(0.3)

    log(ctx, f"Kitsu: {len(items)} animes encontrados.", "ok")
    return items


def fetch_simkl(username: str, simkl_token: str, ctx: SyncContext) -> list[AnimeEntry]:
    """Busca a lista de anime do Simkl (AUTH V2). O username e apenas identificador local."""
    import os

    client_id = os.environ.get("SIMKL_CLIENT_ID", "").strip()
    if not client_id:
        raise RuntimeError("Defina SIMKL_CLIENT_ID com o Client ID da aplicação Simkl AUTH V2.")
    if not simkl_token:
        raise RuntimeError("Token Simkl ausente. Execute com --auth simkl ou informe --tokens simkl=TOKEN.")

    params = urllib.parse.urlencode({
        "client_id": client_id,
        "app-name": "anijunban-sync",
        "app-version": "1.1",
        "extended": "ids_only",
    })
    url = f"https://api.simkl.com/sync/all-items?{params}"
    headers = {
        "Authorization": f"Bearer {simkl_token}",
        "User-Agent": "AniJunbanSync/1.1",
        "Accept": "application/json",
    }
    log(ctx, f"Buscando biblioteca Simkl para '{username}'...")
    data = http_get(url, headers=headers, ctx=ctx)
    items: list[AnimeEntry] = []
    for row in data.get("anime", []) or []:
        media = row.get("show") or {}
        ids = media.get("ids") or {}
        simkl_id = ids.get("simkl")
        mal_id = ids.get("mal") or ""
        anilist_id = ids.get("anilist") or ""
        kitsu_id = ids.get("kitsu") or ""
        status = STATUS_MAP_SIMKL.get(str(row.get("status") or "").lower(), "")
        items.append(AnimeEntry(
            source="simkl",
            id=str(anilist_id or kitsu_id or simkl_id or mal_id or ""),
            mal_id=str(mal_id),
            nome=media.get("title") or "",
            score=str(row.get("user_rating") or ""),
            status=status,
            watched_episodes=str(row.get("watched_episodes_count") or 0),
            total_episodes=str(row.get("total_episodes_count") or 0),
            extra={"simkl_id": str(simkl_id or ""), "anilist_id": str(anilist_id),
                   "kitsu_id": str(kitsu_id), "year": media.get("year")},
        ))
    log(ctx, f"Simkl: {len(items)} animes encontrados.", "ok")
    return items


FETCHERS: dict[str, Callable[[str, SyncContext, str], list[AnimeEntry]]] = {
    "anilist": lambda username, ctx, _: fetch_anilist(username, ctx),
    "mal": lambda username, ctx, _: fetch_mal(username, ctx),
    "kitsu": lambda username, ctx, token: fetch_kitsu(username, token, ctx),
    "simkl": lambda username, ctx, token: fetch_simkl(username, token, ctx),
}


# ---------------------------------------------------------------------------
# Normalizacao / merge
# ---------------------------------------------------------------------------

def normalize_entries(entries: list[AnimeEntry]) -> list[AnimeEntry]:
    """Remove duplicatas por chave (mal_id > id > nome), mesclando campos vazios."""
    merged: dict[str, AnimeEntry] = {}
    for e in entries:
        key = e.key()
        if not key:
            continue
        if key not in merged:
            merged[key] = e
            continue
        base = merged[key]
        for fld in ("mal_id", "nome", "score", "status", "watched_episodes", "total_episodes",
                    "start_date", "finish_date", "notes", "times_watched", "rewatching"):
            if not getattr(base, fld) and getattr(e, fld):
                setattr(base, fld, getattr(e, fld))
        if e.source and e.source not in (base.extra.get("sources") or []):
            sources = list(base.extra.get("sources", []))
            sources.append(e.source)
            base.extra["sources"] = sources
    return list(merged.values())


# ---------------------------------------------------------------------------
# Escritores de saida
# ---------------------------------------------------------------------------

def write_csv(entries: list[AnimeEntry], output_file: str) -> str:
    fieldnames = [
        "source", "id", "mal_id", "nome", "score", "status",
        "watched_episodes", "total_episodes", "start_date", "finish_date",
        "notes", "times_watched", "rewatching",
    ]
    with open(output_file, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for e in entries:
            writer.writerow(e.to_csv_row())
    return output_file


def read_csv(input_file: str) -> list[AnimeEntry]:
    entries: list[AnimeEntry] = []
    with open(input_file, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            entries.append(AnimeEntry.from_csv_row(row))
    return entries


def cdata(text: str) -> str:
    safe = (text or "").replace("]]>", "]]]]><![CDATA[>")
    return f"<![CDATA[{safe}]]>"


def convert_score_kitsu_to_mal(rating_twenty: Any) -> int:
    if rating_twenty is None or rating_twenty == "":
        return 0
    try:
        val = float(rating_twenty) / 2.0
        if val <= 0:
            return 0
        return min(10, int(math.floor(val + 0.5)))
    except (ValueError, TypeError):
        return 0


def build_mal_xml(entries: list[AnimeEntry], mal_user_id: str = "0", mal_username: str = "sync",
                  update_on_import: int = 1) -> str:
    counts = {s: 0 for s in STATUS_ORDER}
    for item in entries:
        st = item.status or "plan_to_watch"
        if st in counts:
            counts[st] += 1

    total_anime = len(entries)
    lines = [
        '<?xml version="1.0" encoding="UTF-8" ?>',
        "\t\t<!--",
        "\t\t Created by AniJunban Sync",
        "\t\t-->",
        "\t\t",
        "\t\t<myanimelist>",
        "\t\t\t<myinfo>",
        f"\t\t\t\t<user_id>{mal_user_id}</user_id>",
        f"\t\t\t\t<user_name>{cdata(mal_username)}</user_name>",
        "\t\t\t\t<user_export_type>1</user_export_type>",
        f"\t\t\t\t<user_total_anime>{total_anime}</user_total_anime>",
        f"\t\t\t\t<user_total_watching>{counts['watching']}</user_total_watching>",
        f"\t\t\t\t<user_total_completed>{counts['completed']}</user_total_completed>",
        f"\t\t\t\t<user_total_onhold>{counts['on_hold']}</user_total_onhold>",
        f"\t\t\t\t<user_total_dropped>{counts['dropped']}</user_total_dropped>",
        f"\t\t\t\t<user_total_plantowatch>{counts['plan_to_watch']}</user_total_plantowatch>",
        "\t\t\t</myinfo>",
    ]
    for item in entries:
        lines.extend([
            "\t\t\t\t<anime>",
            f"\t\t\t\t\t<series_animedb_id>{item.mal_id or item.id}</series_animedb_id>",
            f"\t\t\t\t\t<series_title>{cdata(item.nome)}</series_title>",
            "\t\t\t\t\t<series_type>TV</series_type>",
            f"\t\t\t\t\t<series_episodes>{item.total_episodes}</series_episodes>",
            "\t\t\t\t\t<my_id>0</my_id>",
            f"\t\t\t\t\t<my_watched_episodes>{item.watched_episodes}</my_watched_episodes>",
            f"\t\t\t\t\t<my_start_date>{item.start_date}</my_start_date>",
            f"\t\t\t\t\t<my_finish_date>{item.finish_date}</my_finish_date>",
            "\t\t\t\t\t<my_rated></my_rated>",
            f"\t\t\t\t\t<my_score>{item.score}</my_score>",
            "\t\t\t\t\t<my_storage></my_storage>",
            "\t\t\t\t\t<my_storage_value>0.00</my_storage_value>",
            f"\t\t\t\t\t<my_status>{STATUS_MAP_MAL_XML.get(item.status, 'Plan to Watch')}</my_status>",
            f"\t\t\t\t\t<my_comments>{cdata(item.notes)}</my_comments>",
            f"\t\t\t\t\t<my_times_watched>{item.times_watched}</my_times_watched>",
            "\t\t\t\t\t<my_rewatch_value></my_rewatch_value>",
            f"\t\t\t\t\t<my_priority>LOW</my_priority>",
            f"\t\t\t\t\t<my_tags>{cdata('')}</my_tags>",
            f"\t\t\t\t\t<my_rewatching>{item.rewatching}</my_rewatching>",
            "\t\t\t\t\t<my_rewatching_ep>0</my_rewatching_ep>",
            "\t\t\t\t\t<my_discuss>1</my_discuss>",
            "\t\t\t\t\t<my_sns>default</my_sns>",
            f"\t\t\t\t\t<update_on_import>{update_on_import}</update_on_import>",
            "\t\t\t\t</anime>",
            "\t\t\t",
        ])
    lines.append("\t\t</myanimelist>\n")
    return "\n".join(lines)


def write_mal_xml_gz(entries: list[AnimeEntry], output_path: str, **kwargs) -> list[str]:
    written: list[str] = []
    xml_content = build_mal_xml(entries, **kwargs)
    xml_bytes = xml_content.encode("utf-8")
    if output_path.endswith(".xml"):
        gz_path = output_path + ".gz"
        raw_path = output_path
    elif output_path.endswith(".xml.gz"):
        gz_path = output_path
        raw_path = output_path[:-3]
    else:
        gz_path = output_path + ".xml.gz"
        raw_path = output_path + ".xml"
    with gzip.open(gz_path, "wb") as gz_file:
        gz_file.write(xml_bytes)
    written.append(gz_path)
    with open(raw_path, "wb") as raw_file:
        raw_file.write(xml_bytes)
    written.append(raw_path)
    return written


# ---------------------------------------------------------------------------
# Escritores de destino (API)
# ---------------------------------------------------------------------------

def write_to_mal_api_v2(entries: list[AnimeEntry], mal_token: str, ctx: SyncContext) -> dict[str, int]:
    """Envia entradas para o MAL API v2 (PUT /anime/{id}/my_status)."""
    stats = {"ok": 0, "fail": 0, "skipped": 0}
    headers = {"Authorization": f"Bearer {mal_token}", "Content-Type": "application/x-www-form-urlencoded"}
    for e in entries:
        if not e.mal_id:
            stats["skipped"] += 1
            log(ctx, f"Pulando '{item_nome(e)}' sem MAL ID.", "warn")
            continue
        status_map = {
            "watching": "watching",
            "completed": "completed",
            "on_hold": "on_hold",
            "dropped": "dropped",
            "plan_to_watch": "plan_to_watch",
        }
        status = status_map.get(e.status, "plan_to_watch")
        body = urllib.parse.urlencode({
            "status": status,
            "score": e.score or "0",
            "num_watched_episodes": e.watched_episodes or "0",
        }).encode("utf-8")
        url = f"https://api.myanimelist.net/v2/anime/{e.mal_id}/my_status"
        req = urllib.request.Request(url, data=body, headers=headers, method="PUT")
        try:
            with urllib.request.urlopen(req, timeout=ctx.timeout) as resp:
                if resp.status in (200, 201, 204):
                    stats["ok"] += 1
                    log(ctx, f"OK MAL v2: {item_nome(e)}", "debug")
                else:
                    stats["fail"] += 1
                    log(ctx, f"FALHA MAL v2 {item_nome(e)}: HTTP {resp.status}", "err")
        except Exception as ex:
            stats["fail"] += 1
            log(ctx, f"Erro MAL v2 {item_nome(e)}: {ex}", "err")
        time.sleep(0.4)
    return stats


def item_nome(e: AnimeEntry) -> str:
    return e.nome or f"#{e.id or e.mal_id}"


def write_to_kitsu_api(entries: list[AnimeEntry], kitsu_token: str, user_id: str, ctx: SyncContext) -> dict[str, int]:
    """Cria/atualiza library-entries no Kitsu via API."""
    stats = {"ok": 0, "fail": 0, "skipped": 0}
    headers = {"Authorization": f"Bearer {kitsu_token}", "Content-Type": "application/vnd.api+json",
               "Accept": "application/vnd.api+json"}
    status_map = {
        "watching": "current",
        "completed": "completed",
        "on_hold": "on_hold",
        "dropped": "dropped",
        "plan_to_watch": "planned",
    }
    for e in entries:
        if not e.mal_id:
            stats["skipped"] += 1
            log(ctx, f"Pulando '{item_nome(e)}' sem MAL ID (Kitsu precisa dele para mapear anime).", "warn")
            continue
        status = status_map.get(e.status, "planned")
        score = ""
        try:
            score_val = float(e.score or 0) * 2
            score = str(int(score_val)) if score_val else ""
        except ValueError:
            score = ""
        payload = {
            "data": {
                "type": "library-entries",
                "attributes": {
                    "status": status,
                    "progress": int(e.watched_episodes or 0),
                    "ratingTwenty": score,
                    "notes": e.notes or "",
                    "reconsumeCount": int(e.times_watched or 0),
                    "reconsuming": e.rewatching == "1",
                },
                "relationships": {
                    "user": {"data": {"type": "users", "id": user_id}},
                    "anime": {"data": {"type": "anime", "id": e.mal_id}},
                },
            }
        }
        url = "https://kitsu.io/api/edge/library-entries"
        try:
            res = http_post_json(url, payload, headers=headers, ctx=ctx)
            if res.get("data"):
                stats["ok"] += 1
                log(ctx, f"OK Kitsu: {item_nome(e)}", "debug")
            else:
                stats["fail"] += 1
                log(ctx, f"FALHA Kitsu {item_nome(e)}: sem dados na resposta", "err")
        except Exception as ex:
            stats["fail"] += 1
            log(ctx, f"Erro Kitsu {item_nome(e)}: {ex}", "err")
        time.sleep(0.4)
    return stats


def write_to_anilist_api(entries: list[AnimeEntry], anilist_token: str, ctx: SyncContext) -> dict[str, int]:
    """Cria/atualiza entradas na lista do AniList via GraphQL mutations."""
    stats = {"ok": 0, "fail": 0, "skipped": 0}
    headers = {
        "Authorization": f"Bearer {anilist_token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "AniJunbanSync/1.0",
    }

    # Status do AniList (MediaListStatus)
    status_map = {
        "watching": "CURRENT",
        "completed": "COMPLETED",
        "on_hold": "PAUSED",
        "dropped": "DROPPED",
        "plan_to_watch": "PLANNING",
    }

    mutation = """
    mutation ($animeId: Int!, $status: MediaListStatus!, $score: Float,
              $progress: Int, $notes: String, $startedAt: FuzzyDateInput,
              $finishedAt: FuzzyDateInput) {
      SaveAnimeListEntry(input: {
        animeId: $animeId
        status: $status
        score: $score
        progress: $progress
        notes: $notes
        startedAt: $startedAt
        finishedAt: $finishedAt
      }) {
        id
        status
        score
        progress
      }
    }
    """

    for e in entries:
        anime_id = (e.extra or {}).get("anilist_id") or (e.id if e.source == "anilist" else "")
        if not anime_id:
            stats["skipped"] += 1
            log(ctx, f"Pulando '{item_nome(e)}' sem ID do AniList (não é seguro usar ID de outro catálogo).", "warn")
            continue

        status = status_map.get(e.status, "PLANNING")
        try:
            score_val = float(e.score or 0)
        except ValueError:
            score_val = 0.0

        try:
            progress = int(e.watched_episodes or 0)
        except ValueError:
            progress = 0

        started_at = _anilist_fuzzy_date(e.start_date)
        finished_at = _anilist_fuzzy_date(e.finish_date)

        variables = {
            "animeId": int(anime_id),
            "status": status,
            "score": score_val if score_val > 0 else None,
            "progress": progress if progress > 0 else None,
            "notes": e.notes or None,
            "startedAt": started_at,
            "finishedAt": finished_at,
        }

        url = "https://graphql.anilist.co"
        try:
            res = http_post_json(url, {"query": mutation, "variables": variables}, headers=headers, ctx=ctx)
            if res.get("data", {}).get("SaveAnimeListEntry"):
                stats["ok"] += 1
                log(ctx, f"OK AniList: {item_nome(e)}", "debug")
            else:
                stats["fail"] += 1
                errors = res.get("errors") or []
                msg = errors[0].get("message", "sem dados") if errors else "sem dados"
                log(ctx, f"FALHA AniList {item_nome(e)}: {msg}", "err")
        except Exception as ex:
            stats["fail"] += 1
            log(ctx, f"Erro AniList {item_nome(e)}: {ex}", "err")
        time.sleep(0.4)
    return stats



def write_to_simkl_api(entries: list[AnimeEntry], simkl_token: str, ctx: SyncContext) -> dict[str, int]:
    """Sincroniza entradas de anime via POST /sync/history (Simkl AUTH V2)."""
    import os

    stats = {"ok": 0, "fail": 0, "skipped": 0}
    client_id = os.environ.get("SIMKL_CLIENT_ID", "").strip()
    if not client_id:
        raise RuntimeError("Defina SIMKL_CLIENT_ID com o Client ID da aplicação Simkl AUTH V2.")
    if not simkl_token:
        raise RuntimeError("Token Simkl ausente. Execute com --auth simkl.")

    status_map = {
        "watching": "watching", "completed": "completed", "on_hold": "hold",
        "dropped": "dropped", "plan_to_watch": "plantowatch",
    }
    headers = {
        "Authorization": f"Bearer {simkl_token}",
        "User-Agent": "AniJunbanSync/1.1",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    endpoint = "https://api.simkl.com/sync/history?" + urllib.parse.urlencode({
        "client_id": client_id, "app-name": "anijunban-sync", "app-version": "1.1",
        "skip_auto_watching": "yes",
    })

    # O endpoint aceita lote; limitar o tamanho reduz o impacto de falhas parciais.
    for start in range(0, len(entries), 50):
        batch = entries[start:start + 50]
        shows = []
        for entry in batch:
            ids: dict[str, str] = {}
            if entry.mal_id:
                ids["mal"] = str(entry.mal_id)
            extra = entry.extra or {}
            if extra.get("anilist_id"):
                ids["anilist"] = str(extra["anilist_id"])
            if extra.get("kitsu_id"):
                ids["kitsu"] = str(extra["kitsu_id"])
            if extra.get("simkl_id"):
                try:
                    ids["simkl"] = int(extra["simkl_id"])
                except (TypeError, ValueError):
                    pass
            if not ids and not entry.nome:
                stats["skipped"] += 1
                log(ctx, f"Pulando '{item_nome(entry)}': sem identificador ou título para Simkl.", "warn")
                continue

            item: dict[str, Any] = {"ids": ids} if ids else {"title": entry.nome}
            if entry.nome:
                item["title"] = entry.nome
            try:
                year = int(extra.get("year") or 0)
                if year > 0:
                    item["year"] = year
            except (TypeError, ValueError):
                pass
            simkl_status = status_map.get(entry.status)
            if simkl_status:
                item["status"] = simkl_status
            try:
                rating = int(round(float(entry.score or 0)))
                if 1 <= rating <= 10:
                    item["rating"] = rating
            except (TypeError, ValueError):
                pass
            # Simkl aceita memo apenas no history endpoint; não enviar memo vazio.
            if entry.notes:
                item["memo"] = {"text": entry.notes[:140], "is_private": True}
            try:
                watched = max(0, int(entry.watched_episodes or 0))
                total = max(0, int(entry.total_episodes or 0))
            except (TypeError, ValueError):
                watched, total = 0, 0
            if watched > 0:
                item["episodes"] = [{"number": n} for n in range(1, watched + 1)]
            elif simkl_status == "completed" and total > 0:
                item["episodes"] = [{"number": n} for n in range(1, total + 1)]
            shows.append(item)

        if not shows:
            continue
        try:
            response = http_post_json(endpoint, {"shows": shows}, headers=headers, ctx=ctx)
            not_found = (response.get("not_found") or {}).get("shows") or []
            found = len(shows) - len(not_found)
            stats["ok"] += max(0, found)
            stats["fail"] += len(not_found)
            for missing in not_found:
                log(ctx, f"Simkl não encontrou: {missing.get('title') or missing.get('ids')}", "err")
            log(ctx, f"Simkl lote: {found} processados, {len(not_found)} não encontrados.", "ok" if not not_found else "warn")
        except Exception as ex:
            stats["fail"] += len(shows)
            log(ctx, f"Erro ao enviar lote ao Simkl: {ex}", "err")
        time.sleep(0.4)
    return stats

def _anilist_fuzzy_date(date_str: str) -> dict[str, int | None] | None:
    """Converte YYYY-MM-DD para {year, month, day} do FuzzyDateInput do AniList."""
    if not date_str or date_str == "0000-00-00":
        return None
    parts = date_str.split("-")
    if len(parts) != 3:
        return None
    try:
        return {"year": int(parts[0]), "month": int(parts[1]), "day": int(parts[2])}
    except ValueError:
        return None
