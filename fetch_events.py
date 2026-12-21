import atexit
import contextlib
import copy
import hashlib
import io
import unicodedata
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from google.auth.transport.requests import Request
from google.oauth2 import service_account

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SERVICE_ACCOUNT_PATH = os.path.join(BASE_DIR, "serviceAccountKey.json")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")
OLLAMA_NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX", "8192"))

# ===== 読み取りに使うAI =====
# gemini_api_key.txt（このファイルと同じフォルダ）にAPIキーがあれば Gemini API を使う。
# なければ、今までどおり Ollama を使う。
GEMINI_KEY_PATH = os.path.join(BASE_DIR, "gemini_api_key.txt")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "")  # 空なら、使えるモデルから自動で選ぶ
GEMINI_MIN_INTERVAL = 5.0   # Gemini に続けて頼むときに空ける秒数（無料枠の1分あたりの上限対策）
# Gemini の1日の上限に届いたら、残りを Ollama で読むか（Ollamaを起動していなければ、次の実行に回す）
# GitHub で自動実行するときは Ollama がないので、環境変数 OLLAMA_FALLBACK=0 で使わないようにする
OLLAMA_FALLBACK = os.environ.get("OLLAMA_FALLBACK", "1") != "0"

# ===== 一度読んだ記事を覚えておくファイル =====
# 記事の内容が前回と同じなら、AIに読ませずに前回の結果を使う（AIを使う回数を減らすため）
CACHE_PATH = os.path.join(BASE_DIR, "processed_cache.json")
TODAY_STR = datetime.now().strftime("%Y-%m-%d")

# ===== 1日1回の見直し =====
# これから開催・締切の予定がある記事を開き直し、文章が変わった記事だけをAIで読み直す
REVIEW_STATE_PATH = os.path.join(BASE_DIR, "review_state.json")
# 見直しをする時刻（この時刻より後の、その日最初の実行で見直す）。GitHub では環境変数 REVIEW_HOUR で指定する
REVIEW_HOUR = int(os.environ.get("REVIEW_HOUR", "0"))
REVIEW_MAX_AI = 20  # 見直しでAIに読ませる記事の数の上限（残りは次の日に回す）

# 見直しのときに、まだ読んでいない記事がないかを一覧のこのページ数までさかのぼって確かめる
# （パソコンをつけていない間に、記事が2ページ目以降に流れてしまった場合のため）
CATCHUP_PAGES = 5
CATCHUP_MAX = 20      # 1日にさかのぼって読む記事の数の上限（グループごと。残りは次の日に回す）

# ニュース一覧ページ（{page} にページ番号が入る）。トップページはフォールバック用
SOURCES = [
    {"group": "＝LOVE", "base": "https://equal-love.jp"},
    {"group": "≠ME", "base": "https://not-equal-me.jp"},
    {"group": "≒JOY", "base": "https://nearly-equal-joy.jp"},
]
# ニュース一覧の1ページ目の候補（2ページ目以降は、ページ内の「次へ」リンクをたどる）
NEWS_LIST_STARTS = ["/news/", "/news/1", "/news"]
MAX_ARTICLES_PER_GROUP = 10  # 1グループで読む記事の数（いつもの設定。一覧の1ページ目）
                             # 一時的に増やしたいときは、実行時に --max 600 のように指定する
MAX_LIST_PAGES = 30          # 一覧を何ページ目まで読むか（いつもの上限）
                             # 一時的に変えたいときは、実行時に --pages 20 のように指定する
NEWS_DETAIL_RE = re.compile(r"/news/detail/\d+")

# 公式ニュース以外に読むページ（forTUNE music のイベントページなど）。
# 読みたいページがあれば、ここに {"group": グループ名, "url": URL} の形で書き足してください。
EXTRA_PAGES = [
    {"group": "≒JOY", "url": "https://fortunemusic.jp/joy_202702_sign/"},
    {"group": "≒JOY", "url": "https://ticket.fortunemeets.app/nearly-equal-joy/6th/"},
]
# 公式サイト（記事の本文・バナー・トップページ）にこのサイトへのリンクがあれば、そのページも自動で読む
FOLLOW_LINK_DOMAINS = ["fortunemusic.jp", "fortunemeets.app"]
# 開いたあとにJavaScriptで中身を表示するサイト。
# ふつうに読むと中身が空なので、画面に表示しないブラウザ（Playwright）で開いてから読む
JS_RENDER_DOMAINS = ["fortunemeets.app"]

# ===== メンバー一覧 =====
# メンバーが変わったら、ここを書き換えてください（HTML側の MEMBERS とそろえる）
MEMBERS = {
    "＝LOVE": ["大谷映美里", "大場花菜", "音嶋莉沙", "齋藤樹愛羅", "佐々木舞香",
              "髙松瞳", "瀧脇笙古", "野口衣織", "諸橋沙夏", "山本杏奈"],
    "≠ME": ["尾木波菜", "落合希来里", "蟹沢萌子", "河口夏音", "川中子奈月心", "櫻井もも",
            "鈴木瞳美", "谷崎早耶", "冨田菜々風", "永田詩央里", "本田珠由記",
            "林澪花", "宮野陽菜", "吉野心春"],  # 2026年12月加入
    "≒JOY": ["逢田珠里依", "天野香乃愛", "市原愛弓", "江角怜音", "大信田美月", "大西葵",
             "小澤愛実", "髙橋舞", "藤沢莉子", "村山結香", "山田杏佳", "山野愛月"],
}
ALL_MEMBERS = [m for g in MEMBERS.values() for m in g]

# この人数の割合以上が同時に出てきたら「グループ全員の予定」とみなす
WHOLE_GROUP_RATIO = 0.7
# 本文だけで見つかった名前がこれより多いときは、関連記事などのノイズとみなして使わない
BODY_ONLY_MAX = 4

# 1つの予定として扱う最大の日数（2日連続公演などはOK）。
# これより長い期間は「申込期間・販売期間」の取り違えとみなし、開始日だけの予定にする
MAX_EVENT_DAYS = 4

# 保存する予定に付ける版番号（どの版のスクリプトで保存したかの記録用）
EXTRACTOR_VERSION = "6"

# 記事をきちんと読めたのに予定が見つからないことが、この回数続いたら消す
MISS_LIMIT = 3
MISS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "miss_counts.json")
# これより短い本文は「きちんと読めなかった」とみなし、片付けの判断に使わない
MIN_BODY_CHARS = 200

# 記事本文を何文字まで読むか（短いとメンバーの取りこぼしが起きる）
ARTICLE_MAX_CHARS = 8000

# ニュース一覧の分類ラベルなど、予定名の頭に付いていたら取り除く言葉
TITLE_PREFIX_RE = re.compile(
    r"^(?:\s*(?:\d{4}[./-]\d{1,2}[./-]\d{1,2}|メディア|MEDIA|イベント|EVENT|リリース|RELEASE|チケット|TICKET|"
    r"グッズ|GOODS|ライブ|LIVE|その他|OTHER|NEWS|INFO|お知らせ|TV|RADIO|WEB|MAGAZINE)\s+)+",
    re.IGNORECASE,
)


def clean_title(t: str) -> str:
    cleaned = TITLE_PREFIX_RE.sub("", t or "").strip()
    return cleaned or (t or "").strip()


# サイトに負担をかけないための設定
REQUEST_INTERVAL = 1.5     # ページを1つ読むごとに空ける秒数
RETRY_WAITS = [5, 15, 40]  # 失敗したときに、やり直す前に待つ秒数（3回までやり直す）
PAUSE_AFTER_ERRORS = 3     # 失敗がこの回数続いたら、長めに休む
PAUSE_SECONDS = 120        # そのときに休む秒数

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

SCOPES = ["https://www.googleapis.com/auth/datastore"]


def get_firestore_client_info():
    with open(SERVICE_ACCOUNT_PATH, "r", encoding="utf-8") as f:
        sa_info = json.load(f)
    project_id = sa_info["project_id"]
    creds = service_account.Credentials.from_service_account_file(
        SERVICE_ACCOUNT_PATH, scopes=SCOPES
    )
    creds.refresh(Request())
    base_url = (
        f"https://firestore.googleapis.com/v1/projects/{project_id}"
        f"/databases/(default)/documents"
    )
    return creds, base_url


def to_firestore_value(v):
    if v is None:
        return {"nullValue": None}
    if isinstance(v, list):
        # メンバー一覧などのリストは Firestore の配列として保存する
        return {"arrayValue": {"values": [to_firestore_value(x) for x in v]}}
    if isinstance(v, dict):
        # 申込情報のような「名前つきの項目のまとまり」は Firestore のマップとして保存する
        return {"mapValue": {"fields": {k: to_firestore_value(x) for k, x in v.items()}}}
    return {"stringValue": str(v)}


def to_firestore_fields(ev: dict) -> dict:
    return {k: to_firestore_value(v) for k, v in ev.items()}


# Firestore を読んだ回数（無料枠は1日5万回）。最後に表示する
FS_READS = [0]


def count_reads(n: int):
    FS_READS[0] += max(1, n)


def list_official_docs(creds, base_url: str) -> list:
    """officialEvents の全ドキュメントを取得する"""
    docs = []
    page_token = ""
    while True:
        if not creds.valid:
            creds.refresh(Request())
        headers = {"Authorization": f"Bearer {creds.token}"}
        params = {"pageSize": 300}
        if page_token:
            params["pageToken"] = page_token
        resp = requests.get(f"{base_url}/officialEvents", headers=headers, params=params, timeout=20)
        resp.raise_for_status()
        data = resp.json()
        docs += data.get("documents", [])
        count_reads(len(data.get("documents", [])))
        page_token = data.get("nextPageToken", "")
        if not page_token:
            break
    return docs


def query_docs_by_source(creds, base_url: str, urls) -> list:
    """
    指定した記事URL（sourceUrl）から作られた予定だけを読み込む。
    全件を読むと、件数が増えたときに Firestore の無料枠（1日5万回の読み取り）を超えるため。
    """
    docs = []
    urls = sorted(urls)
    for i in range(0, len(urls), 30):  # Firestore の「IN」は一度に30個まで
        chunk = urls[i:i + 30]
        if not creds.valid:
            creds.refresh(Request())
        headers = {"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"}
        body = {"structuredQuery": {
            "from": [{"collectionId": "officialEvents"}],
            "where": {"fieldFilter": {
                "field": {"fieldPath": "sourceUrl"},
                "op": "IN",
                "value": {"arrayValue": {"values": [{"stringValue": u} for u in chunk]}},
            }},
        }}
        resp = requests.post(f"{base_url}:runQuery", headers=headers, json=body, timeout=30)
        resp.raise_for_status()
        got = [r["document"] for r in resp.json() if "document" in r]
        count_reads(len(got))
        docs += got
    return docs


def delete_doc(creds, doc_name: str):
    if "/officialEvents/" in doc_name:
        _note_bundle(doc_name.rsplit("/", 1)[-1], "del")
    if not creds.valid:
        creds.refresh(Request())
    headers = {"Authorization": f"Bearer {creds.token}"}
    r = requests.delete(f"https://firestore.googleapis.com/v1/{doc_name}", headers=headers, timeout=20)
    r.raise_for_status()


def doc_field(doc: dict, key: str) -> str:
    return (doc.get("fields", {}).get(key, {}) or {}).get("stringValue", "") or ""


def delete_all_official_events(creds, base_url: str) -> int:
    """officialEvents を全部消す（--reset のときだけ使う）"""
    # collect_history.py で集めた過去の予定（archive_…）は消さない
    docs = [d for d in list_official_docs(creds, base_url) if not d["name"].rsplit("/", 1)[-1].startswith(("archive_", BUNDLE_PREFIX))]
    for d in docs:
        delete_doc(creds, d["name"])
    return len(docs)


def set_miss_count(creds, doc_name: str, count: int):
    """予定の「見つからなかった回数」だけを書き換える（ほかの項目はそのまま）"""
    if not creds.valid:
        creds.refresh(Request())
    headers = {"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"}
    r = requests.patch(
        f"https://firestore.googleapis.com/v1/{doc_name}",
        params={"updateMask.fieldPaths": "missCount"},
        headers=headers,
        json={"fields": {"missCount": {"stringValue": str(count)}}},
        timeout=20,
    )
    r.raise_for_status()


def cleanup_stale_events(creds, base_url: str, saved_ids: set, reliable_urls: set, changed_texts=None) -> int:
    """
    間違って保存された予定を、慎重に片付ける。

    ◆ 消さないもの（正しい予定を守るため）
      - 開催日が過ぎた予定（記録として残す）
      - 記事やページが読めなかった予定（ページ削除・サイト停止・デザイン変更など）
      - 記事を読んだのに予定が1件も取れなかった予定（読み取りの失敗とみなす）

    ◆ 消すもの
      記事をきちんと読めて、その記事から別の予定は取れているのに、
      この予定だけが MISS_LIMIT 回続けて出てこなかった場合だけ。
      （1回でも見つかれば、回数は0に戻る）
      ただし、記事の文章が変わって、その日付が記事からなくなった場合（日程変更など）はすぐに消す。
    """
    today = datetime.now().strftime("%Y-%m-%d")
    deleted = 0
    try:
        with open(MISS_PATH, encoding="utf-8") as fp:
            misses = json.load(fp)
    except (OSError, ValueError):
        misses = {}
    try:
        items, _ = read_bundle(creds, base_url)
    except Exception:
        items = None  # 束が読めなければ、前のやり方（Firestore を検索）
    if items is None:
        docs = query_docs_by_source(creds, base_url, reliable_urls)
    else:
        # 束の中から、今回読んだ記事の予定だけを取り出す（Firestore を検索すると、その数だけ読み取りが増える）
        prefix = base_url.split("/v1/", 1)[-1]
        docs = [{"name": f"{prefix}/officialEvents/{k}",
                 "fields": {kk: {"stringValue": str(vv)} for kk, vv in v.items() if isinstance(vv, (str, int))}}
                for k, v in items.items() if v.get("sourceUrl") in reliable_urls]
        for d in docs:
            k = d["name"].rsplit("/", 1)[-1]
            d["fields"]["missCount"] = {"stringValue": str(misses.get(k, 0))}
    for i in list(misses):
        if i in saved_ids:
            misses.pop(i)
    for d in docs:
        doc_id = d["name"].rsplit("/", 1)[-1]
        if doc_id in saved_ids:
            continue  # 今回も見つかった（保存し直したので回数は0に戻っている）
        date_str = doc_field(d, "date")
        if date_str and date_str < today:
            continue  # 過ぎた予定は触らない
        if doc_field(d, "sourceUrl") not in reliable_urls:
            continue  # 今回きちんと読めた記事の予定ではない → 判断しない

        try:
            miss = int(doc_field(d, "missCount") or "0") + 1
        except ValueError:
            miss = 1
        title = doc_field(d, "title")
        new_text = (changed_texts or {}).get(doc_field(d, "sourceUrl"))
        if date_str and new_text and not date_in_article(date_str, new_text):
            print(f"  [削除] {date_str} {title}（記事が更新され、この日付がなくなったため）")
            delete_doc(creds, d["name"])
            deleted += 1
            continue
        if miss >= MISS_LIMIT:
            print(f"  [削除] {date_str} {title}（{miss}回続けて記事から見つからなかったため）")
            delete_doc(creds, d["name"])
            deleted += 1
        else:
            print(f"  [様子見] {date_str} {title}（記事から見つからなかった：{miss}/{MISS_LIMIT}回目）")
            if items is None:
                set_miss_count(creds, d["name"], miss)
            else:
                misses[d["name"].rsplit("/", 1)[-1]] = miss
    try:
        with open(MISS_PATH, "w", encoding="utf-8") as fp:
            json.dump(misses, fp, ensure_ascii=False)
    except OSError:
        pass
    return deleted


# ===== 予定をまとめた「束」（アプリはこれを1回読むだけにする） =====
# 予定を1件ずつ読むと、アプリを1回開くたびに数百回の読み取りになり、Firestore の無料枠
# （1日5万回）をすぐに使ってしまう。そこで全部の予定を JSON にまとめて bundle_0, bundle_1 … に入れておく。
# この束は、このスクリプトが書いた分（保存・一部更新・削除）だけを反映して更新する（毎回全件は読まない）。
BUNDLE_PREFIX = "bundle_"
BUNDLE_VERSION = "1"
BUNDLE_PART_BYTES = 700_000      # 1つのデータは1MBまでなので余裕を持たせる
BUNDLE_REBUILD_DAYS = 7          # ずれが残らないよう、この日数ごとに全件を読んで作り直す
_bundle_changes = {}             # 予定ID → ("set", 全項目) / ("patch", 一部の項目) / ("del", None)


def _note_bundle(doc_id: str, op: str, ev=None):
    if doc_id.startswith(("archive_", BUNDLE_PREFIX)):
        return
    if op == "patch" and doc_id in _bundle_changes and _bundle_changes[doc_id][0] == "set":
        _bundle_changes[doc_id] = ("set", {**_bundle_changes[doc_id][1], **copy.deepcopy(ev)})
    elif op == "patch" and doc_id in _bundle_changes and _bundle_changes[doc_id][0] == "patch":
        _bundle_changes[doc_id] = ("patch", {**_bundle_changes[doc_id][1], **copy.deepcopy(ev)})
    else:
        _bundle_changes[doc_id] = (op, copy.deepcopy(ev))


def from_firestore_value(v: dict):
    if "arrayValue" in v:
        return [from_firestore_value(x) for x in v["arrayValue"].get("values", [])]
    if "mapValue" in v:
        return {k: from_firestore_value(x) for k, x in v["mapValue"].get("fields", {}).items()}
    if "nullValue" in v:
        return None
    for key in ("stringValue", "integerValue", "doubleValue", "booleanValue", "timestampValue"):
        if key in v:
            return v[key]
    return None


def plain_value(v):
    """保存するときと同じ形（文字・配列・マップ）にそろえる"""
    if v is None:
        return None
    if isinstance(v, list):
        return [plain_value(x) for x in v]
    if isinstance(v, dict):
        return {k: plain_value(x) for k, x in v.items()}
    return str(v)


_bundle_cache = []   # 1回の実行で、束は1度だけ読む（読み取りを減らす）


def read_bundle(creds, base_url: str):
    """今の束を読む。(予定ID→項目, 作った日) を返す。なければ (None, "")。この実行で変えた分も反映する"""
    if not _bundle_cache:
        _bundle_cache.append(_read_bundle_raw(creds, base_url))
    events, built = _bundle_cache[0]
    if events is None:
        return None, ""
    events = copy.deepcopy(events)
    for doc_id, (op, ev) in _bundle_changes.items():
        if op == "del":
            events.pop(doc_id, None)
        elif op == "set":
            events[doc_id] = plain_value(ev)
        elif doc_id in events:
            events[doc_id].update(plain_value(ev))
    return events, built


def _read_bundle_raw(creds, base_url: str):
    headers = {"Authorization": f"Bearer {creds.token}"}
    r = requests.get(f"{base_url}/officialEvents/{BUNDLE_PREFIX}0", headers=headers, timeout=20)
    count_reads(1)
    if r.status_code == 404:
        return None, ""
    r.raise_for_status()
    head = {k: from_firestore_value(v) for k, v in r.json().get("fields", {}).items()}
    if head.get("version") != BUNDLE_VERSION:
        return None, ""
    text = head.get("data", "")
    for i in range(1, int(head.get("parts") or 1)):
        r = requests.get(f"{base_url}/officialEvents/{BUNDLE_PREFIX}{i}", headers=headers, timeout=20)
        count_reads(1)
        r.raise_for_status()
        text += from_firestore_value(r.json().get("fields", {}).get("data", {})) or ""
    try:
        items = json.loads(text) if text else []
    except ValueError:
        return None, ""
    return {x["id"]: {k: v for k, v in x.items() if k != "id"} for x in items}, head.get("builtAt", "")


def write_bundle(creds, base_url: str, force: bool = False):
    """このスクリプトで変えた予定を、束に反映する（変わったときだけ書く）"""
    if not creds.valid:
        creds.refresh(Request())
    if force:
        events, built = None, ""
    else:
        if not _bundle_cache:
            _bundle_cache.append(_read_bundle_raw(creds, base_url))
        events, built = copy.deepcopy(_bundle_cache[0][0]), _bundle_cache[0][1]
    old_days = (datetime.now() - datetime.strptime(built[:10], "%Y-%m-%d")).days if built[:10] else 999
    if events is None or old_days >= BUNDLE_REBUILD_DAYS:
        # 束がない・古い → 全件を読んで作り直す（たまにだけ）
        events = {}
        for d in list_official_docs(creds, base_url):
            doc_id = d["name"].rsplit("/", 1)[-1]
            if doc_id.startswith(("archive_", BUNDLE_PREFIX)):
                continue
            events[doc_id] = {k: from_firestore_value(v) for k, v in d.get("fields", {}).items()}
        built = datetime.now().strftime("%Y-%m-%d %H:%M")
        changed = True
        print(f"  [予定の束] 全{len(events)}件から作り直しました")
    else:
        before = json.dumps(events, ensure_ascii=False, sort_keys=True)
        for doc_id, (op, ev) in _bundle_changes.items():
            if op == "del":
                events.pop(doc_id, None)
            elif op == "set":
                events[doc_id] = plain_value(ev)
            elif doc_id in events:
                events[doc_id].update(plain_value(ev))
            # 一部だけ更新した予定が束にないときは、次の作り直しで入る
        changed = json.dumps(events, ensure_ascii=False, sort_keys=True) != before
    _bundle_changes.clear()
    _bundle_cache.clear()
    if not changed:
        return
    items = [{"id": k, **{kk: vv for kk, vv in v.items() if kk != "missCount"}} for k, v in sorted(events.items())]
    text = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
    # 1MBを超えないよう、文字数ではなくバイト数で分ける
    parts, cur, size = [], [], 0
    for ch in text:
        n = len(ch.encode("utf-8"))
        if size + n > BUNDLE_PART_BYTES:
            parts.append("".join(cur)); cur, size = [], 0
        cur.append(ch); size += n
    parts.append("".join(cur))
    headers = {"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"}
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    # 後ろの分から書き、最後に先頭（件数つき）を書く。読む側が途中の状態を見ないように
    for i in range(len(parts) - 1, -1, -1):
        fields = {"data": parts[i], "kind": "bundle"}
        if i == 0:
            fields.update({"parts": str(len(parts)), "version": BUNDLE_VERSION, "updatedAt": now, "builtAt": built, "count": str(len(items))})
        r = requests.patch(f"{base_url}/officialEvents/{BUNDLE_PREFIX}{i}", headers=headers,
                           json={"fields": to_firestore_fields(fields)}, timeout=30)
        r.raise_for_status()
    print(f"  [予定の束] {len(items)}件をまとめて保存しました（{len(parts)}個に分けて保存）")


def upsert_official_event(creds, base_url: str, doc_id: str, ev: dict):
    _note_bundle(doc_id, "set", ev)
    if not creds.valid:
        creds.refresh(Request())
    url = f"{base_url}/officialEvents/{doc_id}"
    headers = {
        "Authorization": f"Bearer {creds.token}",
        "Content-Type": "application/json",
    }
    body = {"fields": to_firestore_fields(ev)}
    resp = requests.patch(url, headers=headers, json=body, timeout=20)
    resp.raise_for_status()


def patch_official_fields(creds, base_url: str, doc_id: str, ev: dict):
    """ev に入っている項目だけを書きかえる（ほかの項目は残す。データがなければ作る）"""
    _note_bundle(doc_id, "patch", ev)
    if not creds.valid:
        creds.refresh(Request())
    url = f"{base_url}/officialEvents/{doc_id}"
    params = [("updateMask.fieldPaths", k) for k in ev]
    headers = {"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"}
    resp = requests.patch(url, headers=headers, params=params, json={"fields": to_firestore_fields(ev)}, timeout=20)
    resp.raise_for_status()


# ===== メンバー判定 =====
def normalize_name_text(s: str) -> str:
    """表記ゆれ（髙/高、齋/斎、空白の有無）をそろえる"""
    s = s or ""
    s = s.replace("髙", "高").replace("齋", "斎").replace("﨑", "崎")
    return re.sub(r"[\s　]", "", s)


# 別の表記・旧名 → 正式な名前（記事に旧名で書かれていても拾えるようにする）
NAME_ALIASES = {
    "林美澪": "林澪花",  # ≠ME加入に伴い改名
}

NORMALIZED_TO_CANONICAL = {normalize_name_text(m): m for m in ALL_MEMBERS}
NORMALIZED_TO_CANONICAL.update({normalize_name_text(k): v for k, v in NAME_ALIASES.items()})


def find_member_names(text: str) -> set:
    t = normalize_name_text(text)
    return {canon for norm, canon in NORMALIZED_TO_CANONICAL.items() if norm in t}


def detect_members(item: dict, title: str, llm_members, use_head: bool = True) -> list:
    """
    出演メンバーを決める。
    1. 見出し・予定名に名前があれば確定
    2. AIが挙げた名前は、本文にも実際に書かれているものだけ採用（AIの思い込み対策）
    3. 本文にだけ出てくる名前は、少人数のときだけ採用（関連記事などのノイズ対策）
    グループのほぼ全員が出てくる場合は「全員の予定」として空リストにする。
    """
    head_hits = find_member_names(f"{item['rawText']} {title}") if use_head else set()
    body_hits = find_member_names(item.get("bodyText", ""))

    llm_hits = set()
    if isinstance(llm_members, str):
        llm_members = re.split(r"[、,，/／\s]+", llm_members)
    if isinstance(llm_members, list):
        for name in llm_members:
            llm_hits |= find_member_names(str(name))
    llm_hits &= (body_hits | head_hits)

    members = head_hits | llm_hits
    if use_head and not members and 0 < len(body_hits) <= BODY_ONLY_MAX:
        members = body_hits

    group_list = MEMBERS.get(item["group"], [])
    if group_list:
        in_group = members & set(group_list)
        if len(in_group) >= len(group_list) * WHOLE_GROUP_RATIO:
            members = members - in_group  # 全員出演 → グループ全体の予定にする

    # メンバー一覧の順番で並べる
    return [m for m in ALL_MEMBERS if m in members]


# 記事の終わりを示す行（ここから下は本文ではない）
ARTICLE_END_LINES = {"BACK", "一覧へ戻る", "NEWS一覧へ", "ニュース一覧へ", "ニュース一覧に戻る", "一覧に戻る"}
# 本文の途中に出てくるが、本文ではない行
ARTICLE_SKIP_LINES = {"SHARE", "SHARE :", "SHARE:", "NEW", "Facebook", "X", "LINE", "Twitter", "ポスト", "シェア"}
# 記事の日付とラベル（例：「2026.12.10メディア」「2026.07.31リリース」）
DATE_LABEL_RE = re.compile(r"^(\d{4})\.(\d{1,2})\.(\d{1,2})\s*(.*)$")


_consecutive_errors = 0  # 続けて失敗した回数（サイトが混んでいるかの目安）


_browser = None      # Playwright のブラウザ（必要になったときだけ起動する）
_playwright = None
_playwright_missing = False


def render_with_browser(url: str) -> str:
    """
    画面に表示しないブラウザでページを開き、JavaScriptで中身が表示されてからHTMLを返す。
    Playwright が入っていなければ、入れ方を表示してエラーにする。
    """
    global _browser, _playwright, _playwright_missing
    if _playwright_missing:
        raise RuntimeError("Playwright が入っていないので、このページは読めません")
    if _browser is None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            _playwright_missing = True
            print("    ※このページを読むには Playwright が必要です。次の2つを一度だけ実行してください：")
            print("        pip install playwright")
            print("        python -m playwright install chromium")
            raise RuntimeError("Playwright が入っていません")
        _playwright = sync_playwright().start()
        _browser = _playwright.chromium.launch(headless=True)
        atexit.register(close_browser)
    page = _browser.new_page(user_agent=HEADERS["User-Agent"])
    try:
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(1500)  # 中身の表示が終わるまで少し待つ
        return page.content()
    finally:
        page.close()


def close_browser():
    global _browser, _playwright
    try:
        if _browser:
            _browser.close()
        if _playwright:
            _playwright.stop()
    except Exception:
        pass
    _browser = _playwright = None


def get_soup(url: str):
    """
    ページを取得する。サイトが混んでいるとき（500番台・429・通信エラー）は、
    少し待ってからやり直す。それでもだめなら諦めてエラーにする。
    """
    global _consecutive_errors
    if any(dom in url for dom in JS_RENDER_DOMAINS):
        print(f"    ブラウザで開いて読んでいます: {url}")
        return BeautifulSoup(render_with_browser(url), "html.parser")
    last_err = None
    for attempt, wait in enumerate([0] + RETRY_WAITS):
        if wait:
            print(f"    サイトが混んでいるようなので {wait} 秒待ってやり直します（{attempt}回目）: {url}")
            time.sleep(wait)
        try:
            resp = requests.get(url, headers=HEADERS, timeout=30)
            if resp.status_code == 429 or resp.status_code >= 500:
                last_err = requests.HTTPError(f"{resp.status_code} Server Error: {url}")
                continue  # 混雑・一時的なエラー → 待ってやり直す
            resp.raise_for_status()  # 404 など → やり直しても無駄なのですぐ諦める
            _consecutive_errors = 0
            resp.encoding = resp.apparent_encoding or "utf-8"
            return BeautifulSoup(resp.text, "html.parser")
        except requests.HTTPError:
            raise
        except Exception as e:  # 通信エラー・タイムアウト → 待ってやり直す
            last_err = e

    _consecutive_errors += 1
    if _consecutive_errors >= PAUSE_AFTER_ERRORS:
        print(f"    失敗が {_consecutive_errors} 回続いたので、サイトを休ませるため {PAUSE_SECONDS} 秒待ちます…")
        time.sleep(PAUSE_SECONDS)
        _consecutive_errors = 0
    raise last_err


def fetch_article(url: str) -> dict:
    """
    記事ページから「タイトル」「掲載日」「分類ラベル」「本文」だけを取り出す。
    メニュー・共有ボタン・バナー・関連ニュースなどは含めない。
    """
    result = {"title": "", "postedDate": "", "label": "", "body": "", "links": [], "images": []}
    try:
        soup = get_soup(url)
    except Exception as e:
        print(f"    記事の取得に失敗: {url} ({e})")
        return result

    # 追いかけて読むべきリンク（forTUNE music・特設サイトなど）は、
    # 本文だけでなくバナーやメニューにも置かれるので、ページ全体から拾う
    result["links"] = follow_links_in(soup, url)

    # ページの題名（ブラウザのタブに出る名前）。「記事タイトル｜サイト名」の形が多い
    page_title = ""
    if soup.title and soup.title.string:
        page_title = re.split(r"\s*[｜|]\s*|\s+[-–—]\s+", soup.title.string.strip())[0].strip()

    for tag in soup(["script", "style", "nav", "header", "footer", "noscript", "aside", "form"]):
        tag.decompose()

    remove_struck_text(soup)

    main_node = soup.find("main") or soup.find("article") or soup.body
    if not main_node:
        return result

    result["images"] = article_images(main_node, url)
    lines = block_lines(main_node)

    # タイトル：
    # 1. ページの題名（コーナー名やサイト名でなければ）
    # 2. 本文エリアの見出しのうち、「NEWS」のようなコーナー名ではないもの
    title = page_title if is_real_title(page_title) else ""
    if not title:
        for h in main_node.find_all(["h1", "h2", "h3", "h4"]):
            text = " ".join(h.get_text(" ", strip=True).split())
            if is_real_title(text):
                title = text
                break

    if not title:
        # 見出しにもページの題名にもタイトルがない → 掲載日の行（2026.12.07 など）のすぐ上の行を使う
        for i, l in enumerate(lines[:30]):
            if DATE_LABEL_RE.match(l):
                for j in range(i - 1, max(-1, i - 4), -1):
                    if is_real_title(lines[j]) and lines[j] not in ("NEW",):
                        title = lines[j]
                        break
                break

    # 本文の始まり：タイトルの行（見つからなければ、掲載日の行の次。それもなければ先頭）
    start = 0
    key = normalize_text(title)[:20]
    if key:
        for i, l in enumerate(lines):
            if key in normalize_text(l):
                start = i + 1
                break
    if start == 0:
        for i, l in enumerate(lines[:20]):
            if DATE_LABEL_RE.match(l):
                start = i + 1
                break
    # 本文の終わり：「BACK」などの行
    end = len(lines)
    for i in range(start, len(lines)):
        if lines[i] in ARTICLE_END_LINES:
            end = i
            break

    # 掲載日とラベル：タイトルの前後にある「2026.12.10メディア」「2025.11.17」のような行
    for l in lines[max(0, start - 5):start + 4] + lines[:20]:
        m = DATE_LABEL_RE.match(l)
        if m:
            y, mo, d, label = m.groups()
            result["postedDate"] = f"{y}-{int(mo):02d}-{int(d):02d}"
            # 「NEW」のような新着の印は分類ではないので外す
            label = re.sub(r"\bNEW\b|新着", "", label, flags=re.IGNORECASE).strip()
            result["label"] = label
            break

    body_lines = [l for l in lines[start:end]
                  if l not in ARTICLE_SKIP_LINES and not DATE_LABEL_RE.match(l)
                  and normalize_text(l) != normalize_text(title)]
    result["title"] = title
    result["body"] = "\n".join(body_lines)[:ARTICLE_MAX_CHARS]
    return result


IMG_SKIP_RE = re.compile(r"logo|icon|banner|bnr|btn|button|sns|share|arrow|spacer|blank|loading|\.svg|\.gif", re.I)


def article_images(node, page_url: str) -> list:
    """記事の本文エリアにある画像のURL（ロゴ・ボタン・小さい画像は除く。最大10枚）"""
    out = []
    for img in node.find_all("img"):
        src = img.get("data-src") or img.get("data-original") or img.get("src") or ""
        if not src or src.startswith("data:"):
            continue
        full = urljoin(page_url, src)
        if IMG_SKIP_RE.search(full):
            continue
        try:
            w = int(str(img.get("width") or "0").replace("px", ""))
        except ValueError:
            w = 0
        if 0 < w < 150:
            continue
        if full not in out:
            out.append(full)
    return out[:10]


def remove_struck_text(soup):
    """取り消し線の文字（変更前の古い情報）を消す。新しい日付とくっついて読み間違えるのを防ぐため"""
    for tag in soup.find_all(["s", "del", "strike"]):
        tag.decompose()
    for tag in soup.find_all(style=re.compile(r"line-through", re.IGNORECASE)):
        if not tag.decomposed:
            tag.decompose()


BLOCK_TAGS = {"p", "div", "li", "ul", "ol", "dl", "dt", "dd", "tr", "table", "section", "article",
              "h1", "h2", "h3", "h4", "h5", "h6", "header", "footer", "blockquote", "pre", "figure",
              "figcaption", "main", "time"}


BLOCK_BREAK = "\ue000"  # 段落の区切りの目印（本文には出てこない文字）


def block_lines(node) -> list:
    """
    段落（p・div・li など）の区切りと <br> だけで改行して、本文の行を取り出す。
    HTMLの中に書かれた改行やスペース（ブラウザでは無視されるもの）は、つなげてしまう。
    （「本日<span>\n12\n</span>月」のように書かれたサイトで、
      「12」「月」「7」「日」と1文字ずつ改行されてしまうのを防ぐ）
    """
    for br in node.find_all("br"):
        br.replace_with(BLOCK_BREAK)
    for el in node.find_all(BLOCK_TAGS):
        el.insert_before(BLOCK_BREAK)
        el.insert_after(BLOCK_BREAK)
    text = node.get_text("")
    # HTMLの中の改行・タブ・連続したスペースは、ブラウザと同じように1つのスペースにする
    text = re.sub(r"[ \t\r\n\f\v\u3000]+", " ", text)
    lines = []
    for line in text.split(BLOCK_BREAK):
        line = line.strip()
        # 日本語の文字のとなりにできた余分なスペースを消す（「＝ LOVE」→「＝LOVE」）
        # 英単語どうしの間のスペース（「LOVE in TOKYO」）は残す
        line = re.sub(r"(?<=[^\x00-\x7F]) (?=\S)|(?<=\S) (?=[^\x00-\x7F])", "", line)
        if line:
            lines.append(line)
    return lines


# 記事タイトルとして使わない言葉（コーナー名・サイト名など）
GENERIC_HEADINGS = {
    "NEWS", "ニュース", "お知らせ", "INFORMATION", "INFO", "TOPICS", "SCHEDULE", "スケジュール",
    "MEDIA", "メディア", "EVENT", "イベント", "LIVE", "ライブ", "RELEASE", "リリース",
    "DISCOGRAPHY", "PROFILE", "プロフィール", "BLOG", "ブログ", "GOODS", "グッズ", "TICKET", "チケット",
}


def is_real_title(text: str) -> bool:
    """「NEWS」のようなコーナー名や、サイト名だけの見出しではないか"""
    t = (text or "").strip()
    if len(t) < 5:
        return False
    if t.upper() in GENERIC_HEADINGS:
        return False
    if re.search(r"オフィシャルサイト|公式サイト|Official Site|Produced by|代アニpresents", t, re.IGNORECASE) \
            and len(t) < 60:
        return False
    return True


def get_number_option(name: str, default: int) -> int:
    """--max 600 / --pages 20 のように指定された数字を読む。なければ default"""
    if name in sys.argv:
        try:
            return max(1, int(sys.argv[sys.argv.index(name) + 1]))
        except (IndexError, ValueError):
            print(f"{name} のあとに数字を書いてください（例：{name} 20）。いつもの設定で続けます。")
    return default


# --counts で使うグループの短い名前
GROUP_ALIASES = {"love": "＝LOVE", "me": "≠ME", "joy": "≒JOY",
                 "＝LOVE": "＝LOVE", "≠ME": "≠ME", "≒JOY": "≒JOY"}


def get_group_counts() -> dict:
    """
    --counts me=50,joy=100 のように指定されたら {"≠ME": 50, "≒JOY": 100} を返す。
    指定がなければ空（＝全グループを読む）。
    """
    if "--counts" not in sys.argv:
        return {}
    try:
        raw = sys.argv[sys.argv.index("--counts") + 1]
    except IndexError:
        return {}
    result = {}
    for part in raw.split(","):
        if "=" not in part:
            continue
        name, num = part.split("=", 1)
        group = GROUP_ALIASES.get(name.strip()) or GROUP_ALIASES.get(name.strip().lower())
        if group and num.strip().isdigit():
            result[group] = max(1, int(num.strip()))
        else:
            print(f"--counts の「{part}」が読めませんでした（例：--counts me=50,joy=100）")
    return result


def get_max_articles(group: str = "") -> int:
    counts = get_group_counts()
    if group in counts:
        return counts[group]
    return get_number_option("--max", MAX_ARTICLES_PER_GROUP)


def get_max_pages() -> int:
    return get_number_option("--pages", MAX_LIST_PAGES)


def links_on_page(page_url: str, base: str) -> list:
    soup = get_soup(page_url)
    return detail_links_in(soup, page_url, base)


def detail_links_in(soup, page_url: str, base: str) -> list:
    """一覧ページの中の、記事ページ（/news/detail/数字）へのリンク"""
    found = []
    for a in soup.find_all("a", href=True):
        href = urljoin(page_url, a["href"]).split("#")[0]
        if href.startswith(base) and NEWS_DETAIL_RE.search(href) and href not in found:
            found.append(href)
    return found


def next_page_url(soup, page_url: str, base: str, current: int) -> str:
    """
    一覧ページにある「次へ」やページ番号のリンクから、次のページのURLを探す。
    （サイトによって /news/?page=2、/news/2、/news/1/?page=2 などURLの形が違うため、
      決め打ちせずにページ内のリンクをたどる）
    """
    want = current + 1
    for a in soup.find_all("a", href=True):
        href = urljoin(page_url, a["href"]).split("#")[0]
        if not href.startswith(base) or "/news" not in href or NEWS_DETAIL_RE.search(href):
            continue
        q = parse_qs(urlparse(href).query)
        if q.get("page") == [str(want)] or q.get("p") == [str(want)]:
            return href
    return ""


def collect_article_urls(source, max_articles: int = 0, max_pages: int = 0) -> list:
    """
    ニュース一覧から、記事ページ（/news/detail/数字）のURLを集める。
    1ページ目から「次のページ」のリンクをたどって、必要な件数がそろうか、
    新しい記事が出てこなくなるまで読む。
    """
    max_articles = max_articles or get_max_articles(source["group"])
    max_pages = max_pages or get_max_pages()
    best = []

    for start in NEWS_LIST_STARTS:
        start_url = source["base"] + start
        urls = []
        page_url = start_url
        page = 1
        while page_url and len(urls) < max_articles and page <= max_pages:
            try:
                soup = get_soup(page_url)
            except Exception:
                break
            new = [u for u in detail_links_in(soup, page_url, source["base"]) if u not in urls]
            if not new:
                break  # 新しい記事が出てこない → 最後のページまで来た
            urls += new
            print(f"[{source['group']}] 一覧 {page} ページ目から {len(new)} 件（合計 {len(urls)} 件）: {page_url}")
            nxt = next_page_url(soup, page_url, source["base"], page)
            if not nxt:
                # ページ送りのリンクが見つからないときは、?page=次の番号 を付けて試す
                base_url = page_url.split("?")[0]
                nxt = f"{base_url}?page={page + 1}"
            page_url = nxt
            page += 1
            time.sleep(REQUEST_INTERVAL)
        if len(urls) > len(best):
            best = urls
        if len(best) >= max_articles:
            break

    if not best:
        # 最後の手段：トップページから記事へのリンクを拾う
        try:
            best = links_on_page(source["base"] + "/", source["base"])
            print(f"[{source['group']}] トップページから {len(best)} 件")
        except Exception:
            pass

    return best[:max_articles]


def follow_links_in(soup, page_url: str) -> list:
    """ページの中の、FOLLOW_LINK_DOMAINS のサイトへのリンク（トップページだけのリンクは除く）"""
    links = []
    for a in soup.find_all("a", href=True):
        href = urljoin(page_url, a["href"]).split("#")[0]
        if not any(dom in href for dom in FOLLOW_LINK_DOMAINS):
            continue
        if href.rstrip("/") == page_url.rstrip("/"):
            continue
        path = urlparse(href).path.strip("/")
        if not path:
            continue  # サイトのトップページだけのリンクは、予定が書かれていないので読まない
        if href not in links:
            links.append(href)
    return links


def make_item(group: str, url: str, art: dict) -> dict:
    return {
        "group": group,
        "sourceUrl": url,
        "rawText": art["title"],
        "postedDate": art["postedDate"],
        "label": art["label"],
        "bodyText": art["body"],
        "images": art.get("images") or [],
    }


def fetch_candidate_items(source, visited: set):
    items = []
    follow = []  # 記事からリンクされていた forTUNE music などのページ
    urls = collect_article_urls(source)
    for n, url in enumerate(urls, 1):
        if url in visited:
            continue
        visited.add(url)
        if n == 1 or n % 10 == 0 or n == len(urls):
            print(f"[{source['group']}] 記事を読んでいます… {n}/{len(urls)}")
        art = fetch_article(url)
        time.sleep(REQUEST_INTERVAL)
        if not art["title"] and not art["body"]:
            continue
        items.append(make_item(source["group"], url, art))
        follow += [l for l in art["links"] if l not in follow]

    # 公式サイトのトップページのバナーからも、特設サイトなどへのリンクを拾う
    try:
        top = get_soup(source["base"] + "/")
        follow += [l for l in follow_links_in(top, source["base"] + "/") if l not in follow]
    except Exception:
        pass

    # 手動で指定したページ
    follow += [p["url"] for p in EXTRA_PAGES if p["group"] == source["group"] and p["url"] not in follow]

    for url in follow:
        if url in visited:
            continue
        visited.add(url)
        art = fetch_article(url)
        time.sleep(REQUEST_INTERVAL)
        if art["title"] or art["body"]:
            print(f"[{source['group']}] 関連ページも読みました: {url}")
            items.append(make_item(source["group"], url, art))

    if not items:
        print(f"[{source['group']}] 記事が見つかりませんでした（サイトの作りが変わった可能性があります）")
    return items


class QuotaExhausted(Exception):
    """Gemini の1日の上限に届いた"""


_gemini_key = None
_gemini_model = None
_gemini_quota_exhausted = False
_last_gemini_call = 0.0


def load_gemini_key() -> str:
    """環境変数 GEMINI_API_KEY か、gemini_api_key.txt の1行目"""
    global _gemini_key
    if _gemini_key is not None:
        return _gemini_key
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        # Windows で拡張子が隠れていると「gemini_api_key.txt.txt」になりやすいので、それも探す
        for path in [GEMINI_KEY_PATH, GEMINI_KEY_PATH + ".txt", os.path.join(BASE_DIR, "gemini_api_key")]:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8-sig") as f:
                    key = f.readline().strip().strip('"').strip("'")
                if key:
                    break
    _gemini_key = key
    return key


def choose_gemini_model(key: str) -> str:
    """
    使えるモデルの一覧から、記事の読み取りに向いたものを選ぶ。
    （モデルの名前は新しいものが出るたびに変わるので、決め打ちしない）
    優先：Flash-Lite（無料枠の回数が多い）→ Flash。正式版を試験版（preview）より優先。
    """
    if GEMINI_MODEL:
        return GEMINI_MODEL
    resp = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                        params={"pageSize": 1000}, headers={"x-goog-api-key": key}, timeout=30)
    resp.raise_for_status()
    best, best_score = None, None
    for m in resp.json().get("models", []):
        name = m.get("name", "").replace("models/", "")
        low = name.lower()
        if "generateContent" not in m.get("supportedGenerationMethods", []):
            continue
        if not low.startswith("gemini") or "flash" not in low:
            continue
        if re.search(r"image|tts|audio|live|embed|vision|computer|robotics", low):
            continue
        kind = 2 if "flash-lite" in low else 1
        stable = 0 if re.search(r"preview|exp", low) else 1
        ver_m = re.search(r"gemini-(\d+(?:\.\d+)?)", low)
        ver = float(ver_m.group(1)) if ver_m else 0.0
        score = (kind, stable, ver, -len(low))
        if best_score is None or score > best_score:
            best, best_score = name, score
    if not best:
        raise RuntimeError("使える Gemini のモデルが見つかりませんでした")
    return best


def gemini_generate_json(prompt: str, images=None) -> dict:
    """Gemini API に頼んで、JSON の答えを受け取る。images は [(mime, base64), ...]（画像も読ませるとき）"""
    global _gemini_model, _gemini_quota_exhausted, _last_gemini_call
    key = load_gemini_key()
    if _gemini_model is None:
        _gemini_model = choose_gemini_model(key)
        print(f"    （読み取りに使うAI：Gemini {_gemini_model}）")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{_gemini_model}:generateContent"
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}] + [{"inline_data": {"mime_type": m, "data": d}} for m, d in (images or [])]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
    }
    for attempt in range(4):
        wait = GEMINI_MIN_INTERVAL - (time.time() - _last_gemini_call)
        if wait > 0:
            time.sleep(wait)
        _last_gemini_call = time.time()
        r = requests.post(url, headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                          json=body, timeout=120)
        if r.status_code == 429:
            text = r.text
            if re.search(r"per ?day|PerDay|daily", text, re.IGNORECASE):
                _gemini_quota_exhausted = True
                raise QuotaExhausted("Gemini の今日の無料枠を使い切りました")
            print("    Gemini が混んでいるので30秒待ってやり直します…")
            time.sleep(30)
            continue
        if r.status_code >= 500:
            print(f"    Gemini のサーバーエラー（{r.status_code}）。20秒待ってやり直します…")
            time.sleep(20)
            continue
        if r.status_code in (400, 401, 403):
            raise RuntimeError(f"Gemini API キーまたは設定に問題があります（{r.status_code}）: {r.text[:200]}")
        r.raise_for_status()
        cands = r.json().get("candidates") or []
        if not cands:
            raise RuntimeError("Gemini から答えが返ってきませんでした")
        text = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
        return json.loads(text)
    raise RuntimeError("Gemini に何度頼んでも答えが返ってきませんでした")


def ollama_generate_json(prompt: str) -> dict:
    """Ollama（パソコンの中のAI）に頼んで、JSON の答えを受け取る"""
    payload = {
        "model": OLLAMA_MODEL,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {
            # Ollamaの初期設定（2048）だと長い記事で指示文が切り捨てられるので広げる
            "num_ctx": OLLAMA_NUM_CTX,
            # 毎回同じ答えになるように、ランダムさをなくす
            "temperature": 0,
        },
    }
    # 長い記事では、指示文＋本文＋答えが入りきるように広げる（日本語は1文字0.7〜0.8トークンくらい）
    need = int(len(prompt) * 0.8) + 3000
    if need > OLLAMA_NUM_CTX:
        payload["options"]["num_ctx"] = min(16384, (need // 2048 + 1) * 2048)
    r = requests.post(OLLAMA_URL, json=payload, timeout=600)
    r.raise_for_status()
    return json.loads(r.json().get("response", "{}"))


_quota_notice_shown = False


def ai_generate_json(prompt: str) -> dict:
    """APIキーがあれば Gemini、なければ（または今日の上限に届いたら）Ollama で読み取る"""
    global _quota_notice_shown
    if load_gemini_key() and not _gemini_quota_exhausted:
        try:
            return gemini_generate_json(prompt)
        except QuotaExhausted:
            pass
    if load_gemini_key() and _gemini_quota_exhausted:
        if not _quota_notice_shown:
            _quota_notice_shown = True
            print("    ※Gemini の今日の無料枠を使い切りました。"
                  + ("残りは Ollama で読みます。" if OLLAMA_FALLBACK else "残りは次の実行で読みます。"))
        if not OLLAMA_FALLBACK:
            raise QuotaExhausted("Gemini の今日の無料枠を使い切りました")
    return ollama_generate_json(prompt)


# ===== 出演情報・掲載情報を、AIを使わずに読む =====
# 公式サイトの出演情報は「【番組名】〇〇」「【放送日】2026年12月7日（月）」の形でそろっているので、直接読み取る
MEDIA_LINE_RE = re.compile(r"^【([^】]{1,12})】(.*)$")
MEDIA_LABELS = {
    "name": {"番組名", "番組", "雑誌名", "誌名", "書籍名", "媒体名", "新聞名", "サイト名", "配信番組名", "作品名", "タイトル"},
    "date": {"放送日", "放送日時", "OA日", "オンエア日", "配信日", "配信日時", "公開日", "公開日時", "発売日", "掲載日", "出演日", "出演日時", "日時", "日程"},
    "time": {"時間", "放送時間", "配信時間", "出演時間"},
    "place": {"放送局", "配信", "配信先", "配信媒体", "配信サイト", "媒体", "チャンネル", "出版社", "発行元", "掲載媒体", "会場"},
    "members": {"出演", "出演者", "出演メンバー", "掲載メンバー", "掲載", "メンバー"},
}
MEDIA_TITLE_RE = re.compile(r"【(?:出演|メディア|掲載|放送|配信|番組)情報】")
MEDIA_SKIP_TITLE_RE = re.compile(r"中止|延期|見合わせ|変更|休止|休演|お詫び")
# これが書かれた記事は、申込の情報もあるかもしれないので、AIにも読ませる
MEDIA_NEEDS_AI_RE = re.compile(r"応募|申込|申し込|観覧|受付|抽選|チケット|締切")


def media_dates(value: str, posted: str) -> list:
    """「2026年12月7日（月）」「12月7日（月）・14日（月）」などの日付のリスト"""
    result, y, m = [], "", ""
    for yy, mm, dd in re.findall(r"(?:(?:(\d{4})年)?(\d{1,2})月)?(\d{1,2})日", value):
        if mm:
            y, m = yy or (y if int(mm) >= int(m or 0) else ""), mm
        ds = to_date_str(y, m, dd, posted) if m else ""
        if ds and ds not in result:
            result.append(ds)
    # 「1月4日より毎週」「12月7日〜14日」は、始まりの日だけにする
    return result[:1] if re.search(r"日(?:\([^)]*\))?(?:より|から|[〜~])|毎週", value) else result


def media_specs(item: dict) -> list:
    """出演情報・掲載情報の記事から読み取った予定（この形で書かれていなければ空）"""
    head = item.get("rawText", "")
    if not (MEDIA_TITLE_RE.search(head) or "メディア" in (item.get("label") or "")):
        return []
    if MEDIA_SKIP_TITLE_RE.search(head) or APPLY_ONLY_TITLE_RE.search(head):
        return []
    blocks = [{}]
    lines = [re.sub(r"[ \u3000]+", " ", l.translate(ZEN2HAN)).strip() for l in (item.get("bodyText") or "").splitlines()]
    for i, line in enumerate(lines):
        mt = MEDIA_LINE_RE.match(line)
        if not mt:
            continue
        label = re.sub(r"\s", "", mt.group(1))
        key = next((k for k, names in MEDIA_LABELS.items() if label in names), "")
        value = mt.group(2).strip(" ：:")
        if not value and i + 1 < len(lines) and (
                re.match(r"\d", lines[i + 1]) if key == "date" else not lines[i + 1].startswith("【")):
            value = lines[i + 1]  # ラベルの次の行に書かれている場合
        if not key or not value:
            continue
        if key in ("name", "date") and key in blocks[-1]:
            # 2つ目の番組名 → 次の番組。番組名が同じで放送日だけ2つあるときは、番組名などを引き継ぐ
            blocks.append({} if key == "name" else {k: v for k, v in blocks[-1].items() if k == "name"})
        blocks[-1].setdefault(key, value)

    specs = []
    for b in blocks:
        days = media_dates(b.get("date", ""), item.get("postedDate", ""))
        if not days:
            continue
        # 番組名がなければ、記事のタイトルから【出演情報】と「※メンバー名」を除いて使う
        title = b.get("name") or re.sub(r"【[^】]*】|※.*$", "", head).strip()
        tm = b.get("time", "")
        if not tm:
            in_date = re.search(r"\d{1,2}:\d{2}(?:\s*[-〜~]\s*\d{1,2}:\d{2}|[〜~])?", b["date"])
            tm = in_date.group(0) if in_date else ""
        names = sorted(find_member_names(b.get("members", "")))
        specs.append({"title": title, "type": "メディア出演", "members": names, "applications": [],
                      "dates": [{"date": d, "time": tm, "place": b.get("place", ""), "members": names} for d in days]})
    return specs


def media_events(item: dict) -> list:
    text = f"{item.get('rawText', '')}\n{item.get('bodyText', '')}"
    return [ev for sp in media_specs(item) for ev in build_events_from_spec(item, sp, {}, text, [])]


def fill_from_media(results: list, item: dict) -> int:
    """出演情報の放送日・発売日のうち、results にないものを足す。足した数を返す"""
    old = [e for e in results if e.get("kind") != "news"]
    added = []
    for ev in media_events(item):
        if not any(e["date"] == ev["date"] and (is_same_event(e, ev) or len(old) == 1) for e in old):
            added.append(ev)
    if added:
        for ev in added:
            print(f"    放送日・発売日を記事から直接読み取りました: {ev['date']} {ev['title']}")
        results[:] = old + added  # 予定になったので、「お知らせ」は外す
    return len(added)


# ===== AIの読み間違いを、記事の文章と見比べて直す =====
# 「※山野愛月は、スケジュールの都合により欠席になります」のような、出ない人のお知らせ
ABSENT_RE = re.compile(r"欠席|不参加|休演|休養|出演(?:いた)?しません|参加(?:いた)?しません|出演を見合わせ|参加を見合わせ|対象外")


def absent_only_names(item: dict) -> set:
    """記事の中で「欠席・不参加」の文にしか出てこないメンバー（＝出演者ではない人）"""
    absent, others = [], [MEDIA_TITLE_RE.sub("", item.get("rawText", ""))]
    for sentence in re.split(r"[\n。※]", item.get("bodyText", "")):
        (absent if ABSENT_RE.search(sentence) else others).append(sentence)
    return find_member_names("\n".join(absent)) - find_member_names("\n".join(others))


def article_end_time(app: dict, text: str):
    """
    締切の時刻を記事から読む。「〜2026年11月19日（木）12:00」なら "12:00"。
    締切日は書かれているのに時刻が書かれていなければ ""、締切日が見つからなければ None（判断しない）。
    """
    # 「12/20 9:00」の空白を消すと「12/209:00」になって読めないので、先に区切りを入れておく
    t = normalize_text(re.sub(r"(\d)[ \t\u3000]+(?=\d{1,2}(?::\d{2}|時))", r"\1()", (text or "").translate(ZEN2HAN).replace("：", ":")))
    try:
        _, m, d = [int(x) for x in app["end"].split("-")]
    except ValueError:
        return None
    day = rf"(?:(?:\d{{4}}年)?0?{m}月0?{d}日?|(?:\d{{4}}[./])?0?{m}[./]0?{d}(?!\d))(?:\([^)]*\))?"
    found = []
    for mt in re.finditer(rf"[〜~]{day}(?:(\d{{1,2}})(?::(\d{{2}})|時(?:(\d{{1,2}})分)?))?", t):
        if mt.group(1):
            tm = f"{int(mt.group(1))}:{int(mt.group(2) or mt.group(3) or 0):02d}"
        elif re.match(r"[^〜~■【]{0,8}?(?:\d:\d|\d時|正午)", t[mt.end():]):
            tm = None  # 時刻らしいものはあるが、読めない書き方 → さわらない
        else:
            tm = ""
        found.append((mt.start(), tm))
    if not found:
        return None
    # 同じ締切日の受付がいくつもあるときは、この受付の名前のすぐあとにあるものを使う
    names = token_positions(app_name_tokens(app.get("name", "")), t)
    after = [(pos - n, tm) for pos, tm in found for n in names if pos >= n]
    if after:
        return min(after, key=lambda x: x[0])[1]
    # 受付の名前が見つからないときは、どれも同じ時刻の場合だけ使う
    return found[0][1] if len({tm for _, tm in found}) == 1 else None


# 「公演」にしてはいけない予定（お渡し会・お話し会・生写真・申込の受付など）
NOT_LIVE_RE = re.compile(r"お渡し会|生写真|お話し?会|握手|サイン会|撮影会|ツーショット|ミーグリ|受付|先行|抽選|申込|申し込み|販売|リセール|グッズ|ニアジョイ会|イコラブ会|ノイミー会|配信|放送|オンライン|テレビ|ラジオ|観覧|系「|TOKYO MX|MX1|MX2|テレ東|日テレ|フジテレビ|BSフジ|BS日テレ|BS-TBS|BSテレ東|WOWOW|スカパー|TBS|NHK|CDTV|MUSIC STATION|ミュージックステーション|インスタ|Instagram|SHOWROOM|YouTube|TikTok|ABEMA|ニコ生|ツイキャス|17LIVE|リスパ|Pococha|ミクチャ|生配信|ライブ配信|LIVE配信|月号|増刊|雑誌|写真集|MOOK|ムック|チャンネル|テレ朝", re.I)
MAYBE_LIVE_RE = re.compile(r"発売記念")  # 名前に「ライブ」などがあれば公演
LIVE_TITLE_RE = re.compile(r"ライブ|LIVE|コンサート|CONCERT|ツアー|TOUR|フェス|FES", re.I)
APPLY_WORD_RE = re.compile(r"受付|先行|抽選|申込|申し込み|リセール")
NOT_LIVE_PLACE_RE = re.compile(r"展示ホール|展示会|ストア|ショップ|POP ?UP|ポップアップ|カフェ|CAFE|ギャラリー|ミュージアム|書店|タワーレコード|HMV", re.I)


def _bigram_sim(a: str, b: str) -> float:
    g = lambda t: {t[i:i + 2] for i in range(len(t) - 1)}
    x, y = g(normalize_text(unicodedata.normalize("NFKC", a))), g(normalize_text(unicodedata.normalize("NFKC", b)))
    return 2 * len(x & y) / ((len(x) + len(y)) or 1)


def correct_results(results: list, item: dict) -> int:
    """出演しない人、締切の時刻、公演の種類、名前を書き間違えた重複を直す。直した数を返す（AIは使わない）"""
    absent = absent_only_names(item)
    text = f"{item.get('rawText', '')}\n{item.get('bodyText', '')}"
    fixed = 0
    plain = normalize_text(unicodedata.normalize("NFKC", text))
    # 記事の「」『』に書かれた正しい名前と1〜2文字だけ違う予定名は、書き間違いとして直す（フラインギョウ→フライングジョイ）
    quoted = {m for m in re.findall(r"[「『]([^」』]{4,40})[」』]", unicodedata.normalize("NFKC", text))}
    for ev in results:
        t = ev.get("title", "")
        core = re.sub(r"[「」『』]", "", unicodedata.normalize("NFKC", t))
        if not t or ev.get("kind") == "news" or title_in_text(t, text):
            continue
        for q in quoted:
            if q not in core and abs(len(q) - len(core)) <= 3 and _bigram_sim(q, core) >= 0.5:
                head = re.match(r"(=LOVE|≠ME|≒JOY)\s*", core)
                ev["title"] = (head.group(0) if head else "") + q
                print(f"    予定名の書き間違いを記事に合わせて直しました: {t} → {ev['title']}")
                fixed += 1
                break
    for ev in results:
        t = ev.get("title", "")
        if ev.get("type") == "公演" and ev.get("kind") != "news" and NOT_LIVE_PLACE_RE.search(ev.get("place") or ""):
            ev["type"] = "イベント"
            print(f"    会場がお店・展示なので、種類を「イベント」にしました: {t}（{ev.get('place')}）")
            fixed += 1
            continue
        if ev.get("type") == "公演" and ev.get("kind") != "news" \
                and (NOT_LIVE_RE.search(t) or (MAYBE_LIVE_RE.search(t) and not LIVE_TITLE_RE.search(t))):
            tv = re.search(r"テレビ|ラジオ|系「|TOKYO MX|MX1|MX2|テレ東|日テレ|フジテレビ|BSフジ|BS日テレ|BS-TBS|BSテレ東|WOWOW|スカパー|TBS|NHK|CDTV|MUSIC STATION|ミュージックステーション|放送", t, re.I)
            stream = re.search(r"インスタ|Instagram|SHOWROOM|YouTube|TikTok|ABEMA|ニコ生|ツイキャス|17LIVE|リスパ|Pococha|ミクチャ|生配信|ライブ配信|LIVE配信|配信", t, re.I)
            mag = re.search(r"月号|増刊|雑誌|写真集|MOOK|ムック", t, re.I)
            ev["type"] = "発売" if mag else "メディア出演" if tv or "チャンネル" in t or "テレ朝" in t else "配信" if stream else "イベント"
            print(f"    ライブではないので、種類を「{ev['type']}」にしました: {t}")
            fixed += 1
    # 同じ記事・同じ日・同じ会場の公演が2つ → 記事に名前が出てくる方だけ残す（AIの書き間違い対策）
    lives = [ev for ev in results if ev.get("type") == "公演" and ev.get("kind") != "news" and ev.get("place")]
    in_text = lambda ev: normalize_text(unicodedata.normalize("NFKC", re.sub(r"[「」『』]", "", ev.get("title", "")))) in plain
    for i, a in enumerate(lives):
        for b in lives[i + 1:]:
            if a in results and b in results and a.get("date") == b.get("date") and a.get("place") == b.get("place") \
                    and in_text(a) != in_text(b):
                keep, drop = (a, b) if in_text(a) else (b, a)
                merge_into(keep, drop)
                results.remove(drop)
                print(f"    記事にない名前の公演を、同じ日・同じ会場の公演にまとめました: {drop['title']} → {keep['title']}")
                fixed += 1
    for ev in results:
        wrong = [m for m in ev.get("members") or [] if m in absent]
        if wrong:
            ev["members"] = [m for m in ev["members"] if m not in absent]
            print(f"    欠席のお知らせに書かれた人なので、出演者から外しました: {'、'.join(wrong)}（{ev['title']}）")
            fixed += 1
        for a in ev.get("applications") or []:
            if a.get("source") != item["sourceUrl"]:
                continue
            tm = article_end_time(a, text)
            if tm is not None and tm != (a.get("endTime") or ""):
                print(f"    締切の時刻を記事に合わせました: {a['name']} {a['end']} {a.get('endTime') or '時刻なし'} → {tm or '時刻なし'}")
                a["endTime"] = tm
                fixed += 1
    # グッズ販売・物販のお知らせの記事からは、公演の予定を作らない（公演は公演・チケットの記事から作る）
    # （グッズ販売の時間が公演の時間として入ってしまうため。例：≒JOY ツアーファイナルのグッズ販売の記事）
    art_title = unicodedata.normalize("NFKC", item.get("rawText", ""))
    if re.search(r"グッズ(?:販売|発売)|物販", art_title):
        for ev in [e for e in results if e.get("type") == "公演" and e.get("kind") != "news"
                   and not re.search(r"グッズ|物販", e.get("title", ""))]:
            results.remove(ev)
            print(f"    グッズ販売の記事なので、公演の予定は作りません: {ev.get('title')}")
            fixed += 1
    # 公演の時間が、開場・開演の書かれていない4時間を超える時間帯なら、グッズ販売などの営業時間なので空にする
    for ev in results:
        if ev.get("type") != "公演" or ev.get("kind") == "news":
            continue
        tm = unicodedata.normalize("NFKC", ev.get("time") or "")
        m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*[-~〜～]\s*(\d{1,2}):(\d{2})", tm)
        if m and not re.search(r"開場|開演|部|回|OPEN|START", tm, re.I) \
                and (int(m[3]) * 60 + int(m[4])) - (int(m[1]) * 60 + int(m[2])) > 240:
            print(f"    公演の時間が営業時間のようなので空にしました: {ev.get('title')}（{ev['time']}）")
            ev["time"] = ""
            fixed += 1
    return fixed


_page_text_cache = {}


def page_text(url: str) -> str:
    """申込の元ページ（forTUNE music など）の文章。1回の実行で同じページは1回だけ読む"""
    if url not in _page_text_cache:
        try:
            art = fetch_article(url)
            _page_text_cache[url] = f"{art.get('title', '')}\n{art.get('body', '')}"
        except Exception:
            _page_text_cache[url] = ""
    return _page_text_cache[url]


CHECK_NOTE = "日付を記事で確認できませんでした。公式の記事で確かめてください"


def fact_check(results: list, item: dict, fetch_pages: bool = True) -> int:
    """
    ファクトチェック：予定を保存する前に、元の記事・ページと見比べる。AIは使わない。
      - 記事に名前が出てこないメンバー、欠席のお知らせにしか出てこないメンバーは外す
      - 申込の締切の時刻は、その申込が書かれたページ（forTUNE music など）と見比べて直す
      - 開催日が記事に見つからない予定には「要確認」の印（check）を付ける（消さない）
    直した数を返す
    """
    text = f"{item.get('rawText', '')}\n{item.get('bodyText', '')}"
    in_article = find_member_names(text) - absent_only_names(item)
    fixed = 0
    for ev in results:
        if ev.get("kind") == "news":
            continue
        extra = [m for m in ev.get("members") or [] if m not in in_article]
        if extra:
            ev["members"] = [m for m in ev["members"] if m in in_article]
            print(f"    [ファクトチェック] 記事に名前がないので外しました: {'、'.join(extra)}（{ev['title']}）")
            fixed += 1
        for a in ev.get("applications") or []:
            src = a.get("source") or ""
            if not src or src == item["sourceUrl"] or not fetch_pages:
                continue  # 同じ記事の申込は correct_results で見ている
            tm = article_end_time(a, page_text(src))
            if tm and tm != (a.get("endTime") or ""):
                print(f"    [ファクトチェック] 締切の時刻を元のページに合わせました: {a['name']} {a['end']} {a.get('endTime') or '時刻なし'} → {tm}")
                a["endTime"] = tm
                fixed += 1
        srcs = {a.get("source") for a in ev.get("applications") or []} - {None, "", item["sourceUrl"]}
        if ev.get("date") and not date_in_article(ev["date"], text) and not (
                fetch_pages and any(date_in_article(ev["date"], page_text(u)) for u in srcs)):
            if ev.get("check") != CHECK_NOTE:
                ev["check"] = CHECK_NOTE
                print(f"    [ファクトチェック] 要確認：{ev['date']} が記事に見つかりません（{ev['title']}）")
                fixed += 1
        elif ev.pop("check", None):
            fixed += 1
    return fixed


def read_article(item: dict):
    """記事1件を読み取る。決まった形の出演情報はAIを使わず、それ以外はAIで読む。戻り値は (結果, AIを使ったか)"""
    has_name = re.search(r"^【(?:番組名|雑誌名|誌名|書籍名)】", item.get("bodyText", ""), re.M)
    if has_name and not MEDIA_NEEDS_AI_RE.search(item.get("bodyText", "")):
        events = media_events(item)
        if events:
            print("    （決まった形の出演情報なので、AIを使わずに読みました）")
            return events, False
    results = extract_event_with_ollama(item)
    if results is not None:
        fill_from_media(results, item)
        correct_results(results, item)
        fact_check(results, item)
    return results, True


# 放送日・配信日が書かれた出演情報の手がかり
BROADCAST_WORD_RE = re.compile(r"放送|オンエア|\bOA\b|配信|生放送|ON AIR|出演|発売")
BROADCAST_DATE_RE = re.compile(r"(?:\d{4}年)?\d{1,2}月\d{1,2}日|\d{1,2}/\d{1,2}")
BROADCAST_RETRY_NOTE = """

【重要】この記事には、テレビ・ラジオ・配信・雑誌などの放送日・配信日・発売日が書かれています。
出演情報として "is_event": true にし、その日を "dates" に入れてください（"type" は「メディア出演」）。
放送日・配信日・発売日がどこにも書かれていない場合だけ "is_event": false にしてください。
"""


def has_broadcast_date(item: dict) -> bool:
    """記事に「放送」「配信」などの言葉と日付が両方書かれているか"""
    text = f"{item.get('rawText', '')}\n{item.get('bodyText', '')}".translate(ZEN2HAN)
    text = re.sub(r"[\s\u3000]", "", text)
    return bool(BROADCAST_WORD_RE.search(text)) and bool(BROADCAST_DATE_RE.search(text))


def extract_event_with_ollama(item):
    member_list_text = "、".join(MEMBERS.get(item["group"], []))
    prompt = f"""
あなたはアイドル公式ニュースからイベント・公演・発売日・配信・握手会/お話し会などの予定を抽出するアシスタントです。
基準日（今日）は {TODAY_STR} です。年が省略されている日付は、文脈や基準日（{TODAY_STR}）をもとに適切な西暦（YYYY-MM-DD）を判定してください。
単なるグッズ再入荷通知やシステム案内、日付が特定できないお知らせの場合は "is_event": false にしてください。
"is_event" が true でも false でも、"summary" には記事の内容を日本語で1〜2文（60〜100文字くらい）にまとめて入れてください。
例：{{"is_event": false, "summary": "瀧脇笙古が雑誌「〇〇」1月号の表紙に登場することが決定。12月20日発売。"}}

【日付の重要なルール】
- "dates" には、イベントが実際に行われる日（開催日・公演日・発売日・放送日・配信日）を、1日ずつ入れてください。
- 開催日・放送日・発売日が基準日（今日）より前でも、記録として残すので、予定として取り出してください。
- ライブBlu-ray・DVD・写真集などの発売のお知らせは、発売日を "type": "発売" の予定として取り出してください（予約受付の期間は "dates" に入れない）。
- 開催日が複数ある場合（例：「2026年12月12日（土）」と「2027年2月14日（日）」）は、それぞれを別の要素として "dates" に入れてください。2つの日付を「〜」でつないだ期間として扱ってはいけません。
- 日付ごとに会場や時間が違う場合は、その日の "place" と "time" に入れてください。
- 「受付期間」「応募期間」「申込期間」「抽選期間」「販売期間」「先行期間」「予約期間」の日付は、開催日ではありません。絶対に "dates" に入れないでください。
- 記事に受付期間しか書かれておらず、開催日がわからない場合は {{"is_event": false}} を返してください。
- "end" は、展示会のように本当に毎日続けて開催される場合だけ入れてください。それ以外は空文字 "" にしてください。
- テレビ・ラジオ・配信で、放送局ごとに放送開始日が違う場合（例：「TOKYO MX：1月4日より」「MBS：1月9日より」）は、
  一番早い放送開始日だけを "dates" に1つ入れ、"place" にその日に放送する局名、"time" に放送時刻を入れてください。
  ほかの局の日付や、毎週の2回目以降の放送日は入れないでください。

グループ: {item['group']}
このグループのメンバー: {member_list_text}
記事タイトル: {item['rawText']}
記事の掲載日: {item.get('postedDate', '') or '不明'}（※掲載日はイベントの開催日とは限りません）
記事の分類: {item.get('label', '') or '不明'}
記事本文（全文）:
{item.get('bodyText', '')}
URL: {item['sourceUrl']}

"title" には、ニュースの分類ラベル（メディア・イベント・リリースなど）や日付を入れないでください。

【テレビ・ラジオ・配信・雑誌などの出演情報】
放送日・配信日・発売日が書かれている出演情報（例：「12月20日(日)22:00〜放送」「1月号 12月23日発売」）は、
必ず "is_event": true にして、その日を "dates" に入れてください。"type" は「メディア出演」にしてください。
番組名・局名は "place" に、放送時刻は "time" に入れてください。

【予定として取り出さないもの】次のような記事は {{"is_event": false}} を返してください。
- 特設サイトの公開・更新、ブログ・SNS・壁紙・ボイスなどの公開や更新のお知らせ
- すでに終わったことの報告（「〜を開催しました」「ありがとうございました」）
- グッズやチケットの内容・デザイン・価格の紹介だけで、行く・見る・買う日が書かれていない記事
- 出演者の変更・欠席・注意事項など、予定そのものではないお知らせ

【チケット・グッズ・申込の案内記事】
公演やイベントのチケット・グッズ・申込の案内記事は、新しい予定を作らず、
"title" にその公演・イベントの名前（例：「＝LOVE in TOKYO DOME「全ては＝LOVE」」）を入れ、
"dates" に公演・イベントの開催日を入れて、申込の情報を "applications" に入れてください。
（同じ公演の予定とまとめられるようにするためです）

"members" には、この予定に出演・参加するメンバーのフルネームを入れてください。
他のグループ（＝LOVE・≠ME・≒JOY）のメンバーが出る場合は、その人も入れてください。
個別握手会・個別お話し会・個別サイン会などで参加メンバーが一覧になっている場合は、一覧の全員を入れてください。
記事に名前が書かれているメンバーだけを入れ、グループ全員の予定や出演者が書かれていない場合は空の配列 [] にしてください。
開催日ごとに参加メンバーが違う場合は、"dates" の各要素の "members" にその日のメンバーを入れてください。
同じ日に第1部・第2部などがあり、部ごとにメンバーが違う場合は、同じ日付の要素を部の数だけ入れ、それぞれの "time" と "members" に部の時間とメンバーを入れてください。
「〇〇は欠席」「〇〇は不参加」のように、出ないと書かれている人は入れないでください。
名前は必ず記事本文に書かれているとおりに書き、記事にない名前を推測で入れないでください。

【申込・受付の情報】
"applications" には、チケットや参加券の申込・受付・抽選・販売の期間を入れてください（これは開催日とは別です）。
- "name"：受付の名前（例：「FC先行受付」「第1次応募受付」「一般発売」「2次受付」）
- "start"：受付開始日 YYYY-MM-DD（わからなければ ""）
- "end"：受付の締切日 YYYY-MM-DD（わからなければ ""）
- "endTime"：締切の時刻。記事に書かれているとおりに入れる（12:00 のこともある。書かれていなければ ""）
- "target"：その受付の対象が限られている場合だけ、対象を書く（例：「市原愛弓 欠席分の振替」「FC会員限定」）。全員向けなら ""
- "eventDates"：その受付が、どの開催日のための受付か（YYYY-MM-DD の配列）。
  開催日ごとに締切が違う場合（例：「1/11分は12/27まで」「2/7分は1/24まで」）は、受付を分けて、それぞれに対象の開催日を入れてください。
  すべての開催日に共通なら []
申込の情報が書かれていなければ空の配列 [] にしてください。

【振替・追加受付・再販・欠席の案内の記事】
メンバーの欠席による振替、追加の応募受付、再販売などの記事は、新しいイベントではありません。
- そのイベントに "apply_only": true を付けてください。
- "title" には、元のイベント名（例：「6thシングル『ロックスター様』発売記念 個別お話し会」）を入れてください。メンバー名や「振替」は入れないでください。
- "dates" には、振替先・対象のイベントの開催日を入れてください。
- "members" は空の配列 [] にしてください（イベントの出演者が変わるわけではないため）。
- 振替などの手続きは "applications" に入れ、"target" に対象（例：「市原愛弓 欠席分の振替」）を書いてください。

【1つの記事に、種類の違うイベントが複数あるとき】
例えば同じ記事に「個別お話し会」と「ツーショット撮影会」が書かれているように、
種類の違うイベント（お話し会・握手会・撮影会・サイン会・ライブなど）が複数ある場合は、
"events" にイベントごとに分けて入れてください。
- "title" には、イベントの種類がわかる名前を入れてください（例：「〇〇発売記念 個別お話し会」「〇〇発売記念 ツーショット撮影会」）。
- それぞれのイベントの "dates"・"members"・"applications" には、そのイベントの情報だけを入れてください。
- 同じ種類のイベントが何日もあるだけの場合は、分けずに1つのイベントの "dates" に日付を並べてください。

必ず次のJSON形式のみで出力してください:
{{
  "is_event": true,
  "summary": "記事の内容を1〜2文で",
  "events": [
    {{
      "title": "予定名（イベントの種類がわかるように）",
      "type": "公演/イベント/発売/配信/メディア出演 のどれか1つ",
      "dates": [
        {{"date": "YYYY-MM-DD", "end": "", "time": "時間や開場・開演情報があれば", "place": "会場や配信媒体などがあれば", "members": []}}
      ],
      "members": [],
      "apply_only": false,
      "applications": [
        {{"name": "FC先行受付", "target": "", "start": "YYYY-MM-DD", "end": "YYYY-MM-DD", "endTime": "HH:MM", "eventDates": []}}
      ]
    }}
  ]
}}
"""
    try:
        data = ai_generate_json(prompt)
        if not isinstance(data, dict):
            raise ValueError("AIの答えの形がおかしい")
        if not data.get("is_event") and has_broadcast_date(item):
            # 放送日・配信日が書かれているのに「予定ではない」と答えた → 一度だけ確かめ直す
            print("    放送日・配信日が書かれた記事なので、AIにもう一度確かめます")
            retry = ai_generate_json(prompt + BROADCAST_RETRY_NOTE)
            if isinstance(retry, dict) and retry.get("is_event"):
                data = retry
        if not data.get("is_event"):
            return [make_news(item, data)]  # 予定ではない記事 → お知らせとして残す

        # イベントのリスト。古い形式（events がなく、1つのイベントだけが書かれている）にも対応する
        specs = data.get("events")
        if not isinstance(specs, list) or not specs:
            specs = [data]

        # 日付のチェックに使う、記事のタイトル＋本文（掲載日の行は本文から除いてある）
        article_text = f"{item.get('rawText', '')}\n{item.get('bodyText', '')}"
        # 記事全体に書かれた申込情報（イベントごとの申込がないときに使う）
        top_apps = clean_applications(data.get("applications"))

        events = []
        valid_specs = [sp for sp in specs if isinstance(sp, dict)]
        for spec in valid_specs:
            events += build_events_from_spec(item, spec, data, article_text, top_apps)
        # 「①〇〇 開催日：…」の形で並んだ予定のうち、AIが落としたものを記事から直接足す
        fill_from_sections(events, item)
        if len(valid_specs) == 1 and events:
            # イベントが1つだけの記事なら、記事の「日時：」の行と見比べて、AIが落とした開催日を足す
            add_missing_dates(events, item, article_text)
        # それでも足りない開催日があれば、その日だけをAIに聞き直す
        ask_again_for_missing(events, item, prompt, article_text)
        share_applications(events)

        if not events:
            # 記事に書かれた開催日が1つもなかった（またはお知らせだった）
            # → 予定にはせず、お知らせとして残す
            return [make_news(item, data)]
        return events
    except Exception as e:
        # 読み取りに失敗した記事は、覚えておかずに次の実行でやり直す
        print(f"[{item['group']}] AIの読み取りに失敗しました（次の実行でやり直します）: {e}")
        return None


# 開催日が書かれている行（例：「■日時：2027年1月20日(水)」「公演日：1月20日」）
LABELED_DATE_RE = re.compile(
    r"(?:開催日時|日時|日程|開催日|公演日)[：:]?\s*(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日"
)
MAX_ADDED_DATES = 4  # これより多い日付が並ぶ記事（ツアーなど）は、会場が日ごとに違うので足さない


def labeled_event_dates(text: str, posted: str) -> list:
    """記事の「日時：」などの行に書かれた開催日（YYYY-MM-DD）のリスト"""
    t = (text or "").translate(ZEN2HAN)
    dates = []
    for y, m, d in LABELED_DATE_RE.findall(t):
        year = int(y) if y else (int(posted[:4]) if posted else datetime.now().year)
        try:
            ds = date(year, int(m), int(d)).isoformat()
        except ValueError:
            continue
        if not y:
            ds = fix_year(ds, posted)
        if ds not in dates:
            dates.append(ds)
    return dates


def add_missing_dates(events: list, item: dict, article_text: str):
    """
    記事の「日時：」の行にあるのに、AIが返さなかった開催日を足す。
    （例：「■日時：2027年1月19日」「■日時：2027年1月20日」なのに、AIが1/19しか返さなかった）
    足した予定の時間・場所・申込は、最初の予定と同じにする。
    """
    labeled = labeled_event_dates(article_text, item.get("postedDate", ""))
    have = {e["date"] for e in events}
    missing = [d for d in labeled if d not in have]
    if not missing or len(labeled) > MAX_ADDED_DATES:
        return
    base = events[0]
    for d in missing:
        ev = {**base, "date": d, "end": "", "periodEnd": "",
              "applications": [a for a in base["applications"]
                               if a["end"] <= d and (not a.get("eventDates") or d in a["eventDates"])]}
        print(f"    記事にある開催日 {d} をAIが落としていたので足しました: {base['title']}")
        events.append(ev)
    events.sort(key=lambda e: e["date"])


# 「①〇〇ライブ」のような、番号つきの見出し
# （公式の記事では、同じ丸数字でも「➄」のような別の文字が混ざっていることがある）
SECTION_HEAD_RE = re.compile(r"^[①-⑳➀-➉❶-❿]\s*(.+)$")
# 行の頭にある開催日（「締切日時：」「当選発表日時：」などは含めない）
EVENT_DATE_LINE_RE = re.compile(
    r"^[■□●○◆◇▼・【\[\s]*(?:開催日時|開催日程|開催日|公演日時|公演日|日時|日程)[】\]]?\s*[：:]?\s*"
    r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日"
)
# 「2026年9月7（月）12:00」のように「日」が抜けていたり、「23：59」と書かれていたりしても読めるようにする
SECTION_APP_RE = re.compile(
    r"^[■●◆・\s]*((?:応募|受付|申込|申し込み)期間)[：:]\s*(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日?[^〜~]*[〜~]\s*"
    r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})(?:日|(?=\())(?:\([^)]*\))?\s*(\d{1,2}[:：]\d{2})?"
)


def to_date_str(y, m, d, posted: str) -> str:
    year = int(y) if y else (int(posted[:4]) if posted else datetime.now().year)
    try:
        ds = date(year, int(m), int(d)).isoformat()
    except ValueError:
        return ""
    return ds if y else fix_year(ds, posted)


def article_sections(item: dict) -> list:
    """
    「①〇〇 ／ 開催日：… ／ 第一部：… ／ 会場：… ／ 応募期間：…」の形で並んだ予定を、
    AIを使わずに記事から読み取る。開催日のない見出し（賞品など）は含めない。
    """
    posted = item.get("postedDate", "")
    blocks = []
    for line in (item.get("bodyText") or "").splitlines():
        head = SECTION_HEAD_RE.match(line)
        if head:
            blocks.append((head.group(1), []))
        elif blocks:
            blocks[-1][1].append(line.translate(ZEN2HAN))

    specs = []
    for head, lines in blocks:
        title = re.sub(r"\s*[（(]?(?:合計|各メンバー|各)\s*[\d,，０-９]+\s*名.*$", "", head).strip()
        ds, times, place, apps = "", [], "", []
        for line in lines:
            m = EVENT_DATE_LINE_RE.match(line)
            if m:
                if ds:
                    break  # 2つ目の開催日からは別の予定かもしれないので読まない
                ds = to_date_str(*m.groups(), posted)
                continue
            m = re.match(r"^(第.{1,2}部|開場|開演|開催)[：:]?\s*(\d{1,2}:\d{2}(?:\s*[-〜~]\s*\d{1,2}:\d{2})?)", line)
            if m and ds:
                times.append(f"{m.group(1)} {m.group(2)}")
                continue
            m = re.match(r"^[■●◆・]?(?:会場|場所|開催場所)[：:]\s*([^(]+)", line)
            if m and ds and not place:
                place = m.group(1).strip()
                continue
            m = SECTION_APP_RE.match(line)
            if m and ds and not apps:
                name, y1, m1, d1, y2, m2, d2, end_time = m.groups()
                apps.append({"name": name, "start": to_date_str(y1, m1, d1, posted),
                             "end": to_date_str(y2, m2, d2, posted), "endTime": (end_time or "").replace("：", ":"),
                             "eventDates": [ds]})
        if title and ds:
            specs.append({"title": title, "type": normalize_type(title), "members": [], "applications": apps,
                          "dates": [{"date": ds, "time": " ／ ".join(times), "place": place}]})
    return specs


# 「▼Aコース 《3枚ご応募》」のような、応募コースの見出し
# 「■【Type A、Type C封入シリアルナンバー抽選対象】」（≠ME）：CDの種類ごとに応募先が違い、1枚で1口
POOL_HEAD_RE = re.compile(r"^[▼■●◆◇□\s]*【(.+?)\s*封入(?:の)?シリアルナンバー.*?対象】")
ONE_SERIAL_RE = re.compile(r"1つのシリアルナンバー?で1口")
COURSE_HEAD_RE = re.compile(r"^[▼■●◆◇□【\s]*([A-ZＡ-Ｚ])\s*コース.*?(\d+)\s*枚")


def cd_campaign(item: dict):
    """
    シングルの応募券で応募できるコース（1口に必要な枚数・締切）を、記事から読み取る。AIは使わない。
    同じコースでも締切が違うものは分ける。コースが書かれた記事でなければ None
    """
    head = item.get("rawText", "")
    nm = re.search(r"^(?:【[^】]*】)?\s*(.*?(?:シングル|アルバム)(?:\s*[「『][^」』]*[」』])?)", head)
    if not nm or APPLY_ONLY_TITLE_RE.search(head):
        return None
    posted = item.get("postedDate", "")
    body = (item.get("bodyText") or "").translate(ZEN2HAN)
    one_serial = bool(ONE_SERIAL_RE.search(normalize_text(body)))
    courses = []  # { label, need, pool, deadline, prizes: [[名前, 締切]] }  締切は (日付, 時刻)
    for line in body.splitlines():
        if re.match(r"^[■●\s]*【?(?:スペシャルプレゼント)?応募(?:概要|方法)】?", line):
            if courses:
                break  # ここから下は応募のしかたの説明
        c = COURSE_HEAD_RE.match(line)
        if c:
            letter = c.group(1).translate(str.maketrans("ＡＢＣＤＥＦ", "ABCDEF"))
            courses.append({"label": f"{letter}コース", "key": letter, "need": int(c.group(2)), "pool": "",
                            "deadline": ("", ""), "prizes": []})
            continue
        pool = POOL_HEAD_RE.match(line)
        if pool and one_serial:
            # 「Type A、Type C」→「Type A・C」
            names = [n.strip() for n in re.split(r"[、,，/／・]", pool.group(1)) if n.strip()]
            name = "・".join([names[0]] + [re.sub(r"^Type[\s-]*", "", n) for n in names[1:]])
            courses.append({"label": "", "key": f"P{len(courses) + 1}-", "need": 1, "pool": name,
                            "deadline": ("", ""), "prizes": []})
            continue
        if not courses:
            continue
        cur = courses[-1]
        sec = SECTION_HEAD_RE.match(line)
        if sec or (cur["pool"] and not cur["prizes"] and "プレゼント" in line):  # 番号のない賞（サイン入りポスターなど）
            prize = re.sub(r"\s*[（(]?(?:合計|各メンバー|各)?\s*[\d,，]+\s*名.*$", "", sec.group(1) if sec else line)
            cur["prizes"].append([re.sub(r"\s*プレゼント$", "", prize).strip(), ("", "")])
            continue
        app = SECTION_APP_RE.match(line)
        if app:
            end = (to_date_str(app.group(5), app.group(6), app.group(7), posted), (app.group(8) or "").replace("：", ":"))
            if cur["prizes"] and not cur["deadline"][0]:
                cur["prizes"][-1][1] = end
            else:
                cur["deadline"] = end
    result = []
    for c in courses:
        by_end = {}
        for prize, end in c["prizes"] or [["", ("", "")]]:
            by_end.setdefault(end if end[0] else c["deadline"], []).append(prize)
        for n, ((end, end_time), prizes) in enumerate(by_end.items(), 1):
            what = prizes[0] + (f" ほか{len(prizes) - 1}件" if len(prizes) > 1 else "")
            result.append({"id": f"{c['key']}{n}", "name": "：".join(x for x in (c["label"], what) if x) or c["pool"],
                           "need": c["need"], "deadline": end, "time": end_time, "pool": c["pool"]})
    if not result:
        return None
    return {"kind": "cd", "group": item["group"], "name": nm.group(1).strip(), "date": "", "title": head,
            "courses": result, "sourceUrl": item["sourceUrl"], "updatedAt": datetime.now(timezone.utc).isoformat()}


# CDの種類の名前（Type A、通常盤、≠ME盤 など）
CD_TYPE_RE = re.compile(r"(Type[\s\-]*[A-ZＡ-Ｚ]\b|通常盤|(?:[＝=≠≒]\s*(?:LOVE|ME|JOY)|イコラブ|ノイミー|ニアジョイ)盤)", re.I)
# 値段（税込を先に書いてあるものを使う。「￥1,800（税抜価格￥1,636）」なら 1800）
CD_PRICE_RE = re.compile(r"(?:[¥￥]\s*([\d,]{3,6})|([\d,]{3,6})\s*円)")


def cd_prices(item: dict):
    """
    シングルの発売のお知らせから、種類ごとの1枚の値段を読む。AIは使わない。
      【Type A】 … 価格：2,200円（税込）  /  ・Type A [CD＋DVD] KIZM-845/6 ￥1,800（税込）
    2種類以上の値段が読めたら [{name, price, serial?}]、読めなければ None
    """
    head = item.get("rawText", "")
    nm = re.search(r"^(?:【[^】]*】)?\s*(.*?(?:シングル|アルバム)(?:\s*[「『][^」』]*[」』])?)", head)
    if not nm:
        return None
    body = unicodedata.normalize("NFKC", item.get("bodyText") or "")
    types, cur = [], None
    for line in body.splitlines():
        tm = CD_TYPE_RE.search(line)
        if tm:
            name = re.sub(r"^Type[\s\-]*", "Type ", tm.group(1).translate(str.maketrans("ＡＢＣＤＥＦＧ", "ABCDEFG")), flags=re.I)
            name = re.sub(r"^Type (\w)", lambda m: "Type " + m.group(1).upper(), name)
            cur = next((t for t in types if t["name"] == name), None)
            if cur is None and len(re.findall(r"Type[\s\-]*[A-Z]\b", line, re.I)) <= 1:  # 「Type A・B・C」のような説明の行は使わない
                cur = {"name": name, "price": 0, "text": ""}
                types.append(cur)
            elif cur is None:
                continue
        if cur is None:
            continue
        cur["text"] += line + "\n"
        if not cur["price"]:
            line2 = re.sub(r"[(（]?(?:税抜|本体)価格?\s*[¥￥]?\s*[\d,]+\s*円?[)）]?", "", line)
            if re.search(r"税抜|本体価格", line2) and "税込" not in line2:
                continue
            pm = CD_PRICE_RE.search(re.sub(r"[A-Z]{2,5}-?\d{3,5}(?:[~〜/／]\d+)?", "", line2))  # 品番の数字は値段ではない
            if pm:
                price = int((pm.group(1) or pm.group(2)).replace(",", ""))
                if 300 <= price <= 20000:
                    cur["price"] = price
    result = []
    for t in types:
        if not t["price"]:
            continue
        x = {"name": t["name"], "price": t["price"]}
        # 通常盤・グループ名の盤（≠ME盤など）には、たいてい応募券が入っていない
        if re.search(r"通常盤", t["name"] + t["text"]) or t["name"].endswith("盤") and "シリアル" not in t["text"]:
            x["serial"] = False
        result.append(x)
    if len(result) < 2:
        return None
    return {"kind": "cd", "group": item["group"], "name": nm.group(1).strip(), "date": "", "types": result}


# ===== Blu-ray・DVD の値段 =====
VIDEO_TITLE_RE = re.compile(r"Blu-?ray|ブルーレイ|DVD", re.I)
# 商品の見出し：【完全生産限定盤】、■通常盤 Blu-ray、・DVD など
VIDEO_HEAD_RE = re.compile(r"^[\s・■●◆◇★☆\-]*(?:【([^】]{2,30})】|((?:完全生産限定|初回(?:仕様|生産)?限定|期間限定|通常|豪華|特装|FC限定|ファンクラブ限定)盤|Blu-?ray|DVD))", re.I)


def line_price(line: str, low: int = 300, high: int = 20000):
    """1行から税込の値段を読む。「￥1,800（税抜価格￥1,636）」なら 1800。読めなければ None"""
    line2 = re.sub(r"[(（]?(?:税抜|本体)価格?\s*[¥￥]?\s*[\d,]+\s*円?[)）]?", "", line)
    if re.search(r"税抜|本体価格", line2) and "税込" not in line2:
        return None
    pm = CD_PRICE_RE.search(re.sub(r"[A-Z]{2,5}-?\d{3,5}(?:[~〜/／]\d+)?", "", line2))  # 品番の数字は値段ではない
    if not pm:
        return None
    price = int((pm.group(1) or pm.group(2)).replace(",", ""))
    return price if low <= price <= high else None


def video_prices(item: dict):
    """
    ライブBlu-ray・DVDの発売のお知らせから、種類ごとの値段を読む。AIは使わない。
      【完全生産限定盤】 Blu-ray3枚組 価格：12,100円（税込）  /  ■通常盤 DVD ￥7,700（税込）
    1種類以上読めたら {kind: "video", name, types: [{name, price}]}、読めなければ None
    """
    head = item.get("rawText", "")
    if not VIDEO_TITLE_RE.search(head) or not re.search(r"発売|リリース|予約", head):
        return None
    name = re.sub(r"^(?:【[^】]*】\s*)+", "", head)
    name = re.sub(r"\s*(?:の)?(?:発売|リリース|予約)(?:決定|開始|受付開始|のお知らせ|情報)?[!！]*.*$", "", name).strip(" 　!！")
    if not name:
        return None
    body = unicodedata.normalize("NFKC", item.get("bodyText") or "")
    types, cur = [], None
    for line in body.splitlines():
        hm = VIDEO_HEAD_RE.match(line)
        if hm:
            label = hm.group(1) or line[hm.start(2):]
            if hm.group(1) and not re.search(r"盤|Blu-?ray|DVD", label, re.I):
                label = None  # 【商品情報】などは商品の名前ではない
            if label:
                label = re.split(r"[:：¥￥(（]|価格|\d{1,3},\d{3}", label)[0].strip()[:25]
            if label:
                cur = next((t for t in types if t["name"] == label), None)
                if cur is None:
                    cur = {"name": label, "price": 0}
                    types.append(cur)
        if cur is not None and not cur["price"]:
            cur["price"] = line_price(line, 1000, 60000) or 0
    result = [{"name": t["name"], "price": t["price"]} for t in types if t["price"]]
    if not result:
        return None
    return {"kind": "video", "group": item["group"], "name": name, "date": "", "types": result}


# ===== グッズの一覧（家計簿でグッズ名を入れると、公式の値段が候補に出る） =====
# グッズ販売のお知らせを、文章と画像から Gemini に2回読ませる。2回の答えが食い違った商品は「要確認」にする。
# Claude が毎日見直した結果は goods_fixes.txt（collector ブランチ）に書かれ、次の実行で反映する。
GOODS_TITLE_RE = re.compile(r"グッズ|物販|GOODS|MERCH", re.I)
GOODS_SKIP_RE = re.compile(r"プレミアム(?:チケット)?グッズ|サイン入り|プレゼント|当選|抽選会|キャンペーン|中止|延期|お詫び|訂正", re.I)
GOODS_STATE_PATH = os.path.join(BASE_DIR, "goods_state.json")
GOODS_FIXES_PATH = os.path.join(BASE_DIR, "goods_fixes.txt")
GOODS_REVIEW_PATH = os.path.join(BASE_DIR, "goods_review.txt")  # 見直し待ちの一覧（中身はJSON。画像はURLだけ）
GOODS_MAX_IMAGES = 10
GOODS_IMAGE_MAX_BYTES = 4_000_000


def is_goods_article(item: dict) -> bool:
    title = item.get("rawText", "")
    return bool(GOODS_TITLE_RE.search(title)) and not GOODS_SKIP_RE.search(title) and not VIDEO_TITLE_RE.search(title)


def make_goods_id(url: str) -> str:
    return "goods_" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:20]


def goods_hash(item: dict) -> str:
    return hashlib.sha256((item.get("bodyText", "") + "|" + "|".join(item.get("images") or [])).encode("utf-8")).hexdigest()[:16]


def load_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except (OSError, ValueError):
        return default


def save_json(path: str, data):
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=1)


def download_images(urls: list) -> list:
    """画像を取ってきて [(url, mime, bytes)] にする（取れなかった画像は飛ばす）"""
    out = []
    for u in urls[:GOODS_MAX_IMAGES]:
        try:
            r = requests.get(u, headers=HEADERS, timeout=30)
            mime = (r.headers.get("Content-Type") or "").split(";")[0].strip()
            if r.status_code == 200 and mime.startswith("image/") and 0 < len(r.content) <= GOODS_IMAGE_MAX_BYTES:
                out.append((u, mime, r.content))
        except Exception as e:
            print(f"    画像を取れませんでした: {u} ({e})")
        time.sleep(REQUEST_INTERVAL)
    return out


GOODS_PROMPT_A = """以下は、アイドルグループ「{group}」の公式サイトのお知らせ「{title}」です。
文章と、付いている画像（グッズの一覧表など）から、販売されるグッズを全部書き出してください。

ルール：
- 値段は税込の金額（数字だけ）。税込と税抜が両方あれば税込。読めないときは 0
- メンバー別・色違いで値段が同じものは1つにまとめる（例：「ソロアクリルスタンド（全12種）」）
- CD・Blu-ray・チケット・送料・手数料・特典（おまけ）は入れない
- 文章にも画像にもない商品は作らない
- from は、値段を文章から読んだら "text"、画像から読んだら "image"

答えはJSONだけ：{{"items": [{{"name": "商品名", "price": 0, "from": "text"}}]}}

【文章】
{body}"""

GOODS_PROMPT_B = """あなたはグッズ売り場の店員です。次のお知らせ（{group}「{title}」）の文章と画像を見て、値札の一覧を作ってください。
1行に1商品。値段は消費税込みの円（数字だけ、わからなければ 0）。同じ値段のメンバー別・柄違いはまとめて1行。
グッズ以外（CD、映像、チケット、送料、購入特典）は書かないでください。

答えはJSONだけ：{{"list": [{{"商品": "名前", "税込": 0}}]}}

【お知らせの文章】
{body}"""


def goods_name_key(name: str) -> str:
    t = unicodedata.normalize("NFKC", name or "").lower()
    t = re.sub(r"[(（][^)）]*[)）]|全\d+種|\d+種|[\s・\-ー〜~「」『』【】]", "", t)
    return t


def read_goods(item: dict, imgs: list) -> list:
    """Gemini に2回読ませて、商品の一覧を返す。[{name, price, from, check}]"""
    body = (item.get("bodyText") or "")[:6000]
    images = [(m, __import__("base64").b64encode(b).decode("ascii")) for _, m, b in imgs]
    a = gemini_generate_json(GOODS_PROMPT_A.format(group=item["group"], title=item["rawText"], body=body), images)
    b = gemini_generate_json(GOODS_PROMPT_B.format(group=item["group"], title=item["rawText"], body=body), images)
    la = [{"name": str(x.get("name") or "").strip(), "price": _to_int(x.get("price")), "from": x.get("from") or ""}
          for x in (a.get("items") or []) if isinstance(x, dict) and str(x.get("name") or "").strip()]
    lb = [{"name": str(x.get("商品") or "").strip(), "price": _to_int(x.get("税込"))}
          for x in (b.get("list") or []) if isinstance(x, dict) and str(x.get("商品") or "").strip()]
    text = unicodedata.normalize("NFKC", body)
    used, result = set(), []
    for x in la:
        best, best_sim = None, 0.0
        for j, y in enumerate(lb):
            if j in used:
                continue
            sim = 1.0 if goods_name_key(x["name"]) == goods_name_key(y["name"]) else _bigram_sim(goods_name_key(x["name"]), goods_name_key(y["name"]))
            if sim > best_sim:
                best, best_sim = j, sim
        price = x["price"]
        check = True
        if best is not None and best_sim >= 0.5:
            used.add(best)
            other = lb[best]["price"]
            if price and other == price:
                check = False
            elif not price and other:
                price = other
        # 文章にその値段が書いてあれば、確かめられたことにする
        if price and re.search(rf"{price:,}円|{price}円|[¥￥]\s*{price:,}|[¥￥]\s*{price}\b", text) and goods_name_key(x["name"])[:4] in goods_name_key(text):
            check = False
        if not price:
            check = True
        result.append({"name": x["name"][:40], "price": price, "from": x["from"], "check": "1" if check else ""})
    for j, y in enumerate(lb):
        if j not in used:
            result.append({"name": y["name"][:40], "price": y["price"], "from": "", "check": "1"})
    return result[:80]


def _to_int(v) -> int:
    try:
        return int(re.sub(r"[^\d]", "", str(v)) or 0)
    except ValueError:
        return 0


def goods_fixes() -> dict:
    """Claude が見直した結果（goods_fixes.txt。中身はJSON）"""
    return load_json(GOODS_FIXES_PATH, {})


def handle_goods(creds, base_url: str, item: dict, news_ids: set, force: bool = False):
    """グッズ販売のお知らせなら、商品と値段を読んで保存する"""
    if not is_goods_article(item):
        return
    url = item["sourceUrl"]
    gid = make_goods_id(url)
    news_ids.add(gid)  # 片付けで消されないように
    state = load_json(GOODS_STATE_PATH, {})
    h = goods_hash(item)
    st = state.get(url)
    if st and st.get("hash") == h and not force and "--goods-force" not in sys.argv:
        return  # 前に読んだときから変わっていない
    if _gemini_quota_exhausted or not load_gemini_key():
        return
    imgs = download_images(item.get("images") or [])
    try:
        items = read_goods(item, imgs)
    except QuotaExhausted:
        return
    except Exception as e:
        print(f"  グッズの読み取りに失敗しました（次の実行でやり直します）: {e}")
        return
    if not items:
        print(f"  [グッズ] 商品を読み取れませんでした：{item['rawText']}")
    state[url] = {"hash": h, "id": gid, "group": item["group"], "title": item["rawText"], "postedDate": item.get("postedDate", ""),
                  "images": item.get("images") or [], "items": items, "body": (item.get("bodyText") or "")[:6000],
                  "at": datetime.now().isoformat(timespec="seconds")}
    save_json(GOODS_STATE_PATH, state)
    save_goods_doc(creds, base_url, url, state[url])
    n_check = sum(1 for x in items if x.get("check"))
    print(f"  [グッズ] {item['rawText']}：{len(items)}品（要確認 {n_check}）")


def save_goods_doc(creds, base_url: str, url: str, st: dict):
    fix = goods_fixes().get(url)
    items = st.get("items") or []
    reviewed = ""
    if fix and fix.get("hash") == st.get("hash") and isinstance(fix.get("items"), list):
        items = [{"name": str(x.get("name", ""))[:40], "price": _to_int(x.get("price")), "from": x.get("from", ""), "check": ""}
                 for x in fix["items"] if x.get("name")]
        reviewed = fix.get("reviewedAt", "")
    doc = {"kind": "goods", "group": st["group"], "name": st["title"], "date": "", "postedDate": st.get("postedDate", ""),
           "sourceUrl": url, "items": items, "reviewedAt": reviewed}
    upsert_official_event(creds, base_url, st["id"], doc)  # 丸ごと保存（新しいデータもすぐ束に入るように）
    st["applied"] = f"{st.get('hash')}|{reviewed}"


def apply_goods_fixes(creds, base_url: str):
    """Claude の見直し結果が新しく届いていれば反映する（AIは使わない）"""
    state = load_json(GOODS_STATE_PATH, {})
    for url in [u for u, st in state.items() if not is_goods_article({"rawText": st.get("title", "")})]:
        prefix = base_url.split("/v1/", 1)[-1]
        delete_doc(creds, f"{prefix}/officialEvents/{state[url]['id']}")  # 今は対象外にしたお知らせ（プレミアムチケットグッズなど）
        print(f"  [グッズ] 対象外のお知らせを外しました：{state[url].get('title')}")
        del state[url]
        save_json(GOODS_STATE_PATH, state)
    fixes = goods_fixes()
    changed = False
    for url, st in state.items():
        fix = fixes.get(url)
        if not fix or fix.get("hash") != st.get("hash"):
            continue
        if st.get("applied") == f"{st.get('hash')}|{fix.get('reviewedAt', '')}":
            continue
        save_goods_doc(creds, base_url, url, st)
        changed = True
        print(f"  [グッズ] 見直し結果を反映しました：{st.get('title')}")
    if changed:
        save_json(GOODS_STATE_PATH, state)


def export_goods_review():
    """
    まだ見直していないグッズの一覧を goods_review.txt に書き出す（collector ブランチに置き、Claude が毎日見直す）。
    公式の画像そのものはリポジトリに入れず、URLだけを書く。
    """
    state = load_json(GOODS_STATE_PATH, {})
    fixes = goods_fixes()
    todo = [(u, st) for u, st in state.items()
            if not (fixes.get(u) and fixes[u].get("hash") == st.get("hash"))
            and (st.get("postedDate") or "9999") >= (datetime.now() - timedelta(days=120)).strftime("%Y-%m-%d")]
    if not todo:
        print("見直しが必要なグッズはありません。")
        save_json(GOODS_REVIEW_PATH, [])
        return
    index = []
    for u, st in todo[:20]:
        price_lines = [l for l in (st.get("body") or "").splitlines() if re.search(r"円|[¥￥]", l)][:40]
        index.append({"url": u, "hash": st.get("hash"), "group": st.get("group"), "title": st.get("title"),
                      "postedDate": st.get("postedDate"), "items": st.get("items"), "priceLines": price_lines,
                      "images": st.get("images") or []})
    save_json(GOODS_REVIEW_PATH, index)
    print(f"見直し用にグッズのお知らせ {len(index)} 件を書き出しました。")


# ===== ライブのチケット代 =====
TICKET_WORD_RE = re.compile(r"席|チケット|料金|入場|一般|指定|自由|立見|スタンディング|VIP|プレミアム|ファミリー|ペア|学割|U-?\d+", re.I)
TICKET_SKIP_RE = re.compile(r"手数料|送料|グッズ|Blu-?ray|DVD|CD|シングル|アルバム|会費|入会|ドリンク|配信|視聴|コース", re.I)


def ticket_prices(item: dict) -> list:
    """
    ライブの記事から、席ごとのチケット代を読む。AIは使わない。
      【チケット料金】全席指定：9,900円（税込）  /  ・ファミリー席 ¥8,800（税込）
    [{name, price}]（読めなければ []）。手数料はプレイガイドや払い方で変わるので読まない
    """
    text = f"{item.get('rawText', '')}\n{item.get('bodyText', '')}"
    if not re.search(r"ライブ|LIVE|公演|コンサート|ツアー|TOUR", text, re.I):
        return []
    result = []
    # 「テラススイート席:11,000円」「ステージ見切れ席:7,700円」のように1行に何席も書かれていることがあるので、●や「」でも区切る
    segments = [seg for line in unicodedata.normalize("NFKC", item.get("bodyText") or "").splitlines()
                for seg in re.split(r"[●■◆]|」「|「|」|※", line) if seg.strip()]
    for line in segments:
        if not TICKET_WORD_RE.search(line) or TICKET_SKIP_RE.search(line):
            continue
        price = line_price(line, 1000, 60000)
        if not price:
            continue
        name = re.split(r"[:：¥￥]|\d{1,3},\d{3}|\d{4,}円", line)[0]
        name = re.sub(r"^[\s・■●◆◇★☆\-※]*|【?(?:チケット)?(?:料金|代金|価格)】?|[（(]税込[)）]", "", name).strip(" 　/／")
        name = re.sub(r"^【[^】]*】", "", name).strip() or "チケット"
        if re.search(r"[「」『』]|=LOVE|≠ME|≒JOY|[にでをはが]$", name) or len(name) > 14:
            name = "指定席"  # 文の切れはし（「≠ME GRAND CONCERT」に など）は名前にしない
        if not any(r["name"] == name for r in result):
            result.append({"name": name[:20], "price": price})
    return result[:8]


# ===== 値段がまだない公演に、チケット代を付ける =====
LIVE_PRICE_FROM = "2025-08-01"          # 家計簿で選べる公演と同じ（この日から先）
LIVE_PRICE_RETRY_DAYS = 7               # 値段が見つからなかった記事は、この日数あけて読み直す
LIVE_PRICE_MAX_PAGES = 40               # 1回に読む記事の数の上限（公式サイトに負担をかけない）
LIVE_PRICE_TRIED_PATH = os.path.join(BASE_DIR, "live_price_tried.json")


def tour_key(title: str) -> str:
    """同じツアーかを比べるための名前（日付・会場・「追加公演」などを除く）"""
    t = unicodedata.normalize("NFKC", title or "")
    t = re.sub(r"=LOVE|≠ME|≒JOY|イコラブ|ノイミー|ニアジョイ", "", t)
    t = re.sub(r"\d{1,4}[/.年月]\d{1,2}日?|\d{1,2}/\d{1,2}|[(（][^)）]*[)）]|追加公演|振替公演|DAY ?\d|\d日目|昼公演|夜公演|第\d部|\bin\b.*$|公演$",
               "", t, flags=re.I)
    return re.sub(r"[\s「」『』【】\[\]・、。,.!?〜~\-ー―:：/]", "", t).lower()


def same_tour(a: str, b: str) -> bool:
    x, y = tour_key(a), tour_key(b)
    if not x or not y:
        return False
    if x == y:
        return True
    # 名前の「頭」が長く同じで、違うのは最後の短い部分（会場・都市名など）だけなら同じツアー
    n = 0
    while n < len(x) and n < len(y) and x[n] == y[n]:
        n += 1
    if re.match(r"\d", x[n:]) or re.match(r"\d", y[n:]):
        return False  # 2025と2026、vol.10とvol.11は別
    return n >= 8 and n >= min(len(x), len(y)) * 0.7 and max(len(x), len(y)) - n <= 8


NEWS_INDEX_PATH = os.path.join(BASE_DIR, "news_index.json")
NEWS_INDEX_MAX_PAGES = 40   # はじめて作るときに読む一覧のページ数（2回目からは新しい記事だけ）


def update_news_index() -> dict:
    """
    公式ニュース一覧の「記事の題名・日付」を news_index.json にためておく（記事の中身は読まない）。
    2回目からは、知っている記事が出てきたところで止める。{URL: {group, title, posted}}
    """
    try:
        with open(NEWS_INDEX_PATH, encoding="utf-8") as fp:
            idx = json.load(fp)
    except (OSError, ValueError):
        idx = {}
    for src in SOURCES:
        known_before = any(v.get("group") == src["group"] for v in idx.values())
        for start in NEWS_LIST_STARTS:
            page_url, page, got = src["base"] + start, 1, 0
            while page_url and page <= NEWS_INDEX_MAX_PAGES:
                try:
                    soup = get_soup(page_url)
                except Exception:
                    break
                new = 0
                for a in soup.find_all("a", href=True):
                    href = urljoin(page_url, a["href"]).split("#")[0]
                    if not (href.startswith(src["base"]) and NEWS_DETAIL_RE.search(href)):
                        continue
                    text = a.get_text(" ", strip=True)
                    m = re.search(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})", text)
                    if href not in idx:
                        new += 1
                    idx[href] = {"group": src["group"], "title": text[:200],
                                 "posted": f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else idx.get(href, {}).get("posted", "")}
                    got += 1
                if not got or (known_before and not new):
                    break  # 記事がない（最後のページ）か、知っている記事だけになった
                print(f"  [{src['group']}] ニュース一覧 {page} ページ目を読みました（記事 {len([v for v in idx.values() if v.get('group') == src['group']])} 件）", flush=True)
                nxt = next_page_url(soup, page_url, src["base"], page) or f"{page_url.split('?')[0]}?page={page + 1}"
                page_url, page = nxt, page + 1
                time.sleep(REQUEST_INTERVAL)
            if got:
                break
    with open(NEWS_INDEX_PATH, "w", encoding="utf-8") as fp:
        json.dump(idx, fp, ensure_ascii=False, indent=0)
    return idx


def article_about_live(article_title: str, live: dict) -> bool:
    """ニュースの題名が、そのライブのチケットの記事らしいか（別の都市の公演の記事は除く）"""
    a = normalize_text(unicodedata.normalize("NFKC", article_title))
    t = unicodedata.normalize("NFKC", live.get("title", ""))
    if not re.search(r"チケット|席|受付|販売|開催決定|決定|料金", a):
        return False
    q = re.findall(r"[「『]([^」』]{3,})[」』]", t)
    if q:
        if not all(normalize_text(x) in a for x in q):
            return False
        # 「」の外の名前も確かめる（「＝LOVE in TOKYO DOME『全ては＝LOVE』」と「DOME LIVE in NAGOYA『全ては＝LOVE』」は別のライブ）
        outside = re.sub(r"[「『][^」』]*[」』]|[^\s「」『』・@＠]{2,4}公演|=LOVE|＝LOVE|≠ME|≒JOY", " ", t)
        outside = normalize_text(re.sub(r"[\s・、,]", "", outside)).lower()
        if len(outside) >= 3 and outside not in a.lower():
            return False
    else:
        key = tour_key(t)
        if len(key) < 6 or key[:max(6, len(key) - 4)] not in tour_key(article_title):
            return False
    city = lambda s: set(re.findall(r"([^\s「」『』・@＠]{2,4})公演", s))
    ca, cl = city(a), city(normalize_text(t))
    return not (ca and cl and not (ca & cl))


def fill_live_prices(creds, base_url: str, force: bool = False) -> int:
    """
    2025年8月からの公演のうち、チケット代がまだないものに値段を付ける（AIは使わない）。
      1. 同じツアーのほかの日に値段があれば、それを使う
      2. なければ、その公演の記事と、同じツアーの名前が出てくるほかの記事（チケット発売のお知らせなど）を読む
    値段が見つからなかった記事は live_price_tried.json に覚えて、7日間は読み直さない（force のときは読み直す）
    """
    items, _ = read_bundle(creds, base_url)
    if items is None:
        items = {d["name"].rsplit("/", 1)[-1]: {k: from_firestore_value(v) for k, v in d.get("fields", {}).items()}
                 for d in list_official_docs(creds, base_url)}
    items = {k: v for k, v in items.items() if not k.startswith(("archive_", BUNDLE_PREFIX))}
    # これからの公演を先に（近い順）、そのあと終わった公演（新しい順）。
    # --live-prices（force）のときは、値段がある公演も見直して、足りない席を足す（今ある席は消さない）
    today = datetime.now().strftime("%Y-%m-%d")
    lives = [(k, v) for k, v in items.items()
             if v.get("type") == "公演" and v.get("kind") != "news" and not v.get("applyOnly")
             and str(v.get("date") or "") >= LIVE_PRICE_FROM and (force or not v.get("ticketPrices"))
             and not NOT_LIVE_RE.search(v.get("title", ""))]
    lives = sorted([x for x in lives if str(x[1].get("date")) >= today], key=lambda kv: str(kv[1].get("date"))) \
        + sorted([x for x in lives if str(x[1].get("date")) < today], key=lambda kv: str(kv[1].get("date")), reverse=True)
    max_pages = LIVE_PRICE_MAX_PAGES * 5 if force else LIVE_PRICE_MAX_PAGES
    if not lives:
        return 0
    try:
        with open(LIVE_PRICE_TRIED_PATH, encoding="utf-8") as fp:
            tried = json.load(fp)
    except (OSError, ValueError):
        tried = {}
    limit = (datetime.now() - timedelta(days=LIVE_PRICE_RETRY_DAYS)).isoformat(timespec="seconds")
    priced = [v for v in items.values() if v.get("type") == "公演" and v.get("ticketPrices")]
    try:
        news_index = update_news_index() if force or not os.path.exists(NEWS_INDEX_PATH) \
            or time.time() - os.path.getmtime(NEWS_INDEX_PATH) > 86400 else json.load(open(NEWS_INDEX_PATH, encoding="utf-8"))
    except Exception as e:
        print(f"  ニュース一覧を読めませんでした: {e}")
        news_index = {}

    def near(d1, d2):  # 半年以上離れたライブの値段は使わない
        try:
            return abs((date.fromisoformat(str(d1)) - date.fromisoformat(str(d2))).days) <= 180
        except ValueError:
            return False
    found = {}   # 今回読んだ記事 → 値段
    pages = 0
    n = 0
    for doc_id, ev in lives:
        g, title = ev.get("group", ""), ev.get("title", "")
        before = list(ev.get("ticketPrices") or [])
        prices = []
        if True:
            # ニュース一覧の題名から、このライブのチケットの記事を探す（新しい順）
            idx_urls = sorted((u for u, v in news_index.items() if v.get("group") == g and article_about_live(v.get("title", ""), ev)
                               and (not v.get("posted") or near(v["posted"], ev.get("date")))),
                              key=lambda u: news_index[u].get("posted", ""), reverse=True)
            merged = []
            for url in idx_urls:
                if url not in found:
                    if pages >= max_pages or (not force and tried.get(url, "") > limit):
                        continue
                    pages += 1
                    print(f"  チケットの記事を読んでいます（{pages}件目）: {news_index[url].get('title', '')[:50]}", flush=True)
                    art = fetch_article(url)
                    time.sleep(REQUEST_INTERVAL)
                    found[url] = ticket_prices(make_item(g, url, art)) if art["body"] else []
                    if not found[url]:
                        tried[url] = datetime.now().isoformat(timespec="seconds")
                for p in found.get(url, []):
                    if not any(m["name"] == p["name"] for m in merged):
                        merged.append(p)
            prices = merged[:10]
        from_articles = bool(prices)
        if not prices and not before:
            # 記事が見つからなければ、同じツアーのほかの日の値段を使う
            same = next((v for v in priced if v.get("group") == g and near(v.get("date"), ev.get("date"))
                         and ((v.get("date") == ev.get("date") and v.get("place") and v.get("place") == ev.get("place"))
                              or same_tour(v.get("title", ""), title))), None)
            prices = list(same["ticketPrices"]) if same else []
        if not prices and not before:
            urls = [ev.get("sourceUrl", "")] + [v.get("sourceUrl", "") for v in items.values()
                                               if v.get("group") == g and same_tour(v.get("title", ""), title)
                                               and near(v.get("date") or v.get("postedDate"), ev.get("date"))]
            for url in dict.fromkeys(u for u in urls if str(u).startswith("http")):
                if url in found:
                    prices = found[url]
                elif not force and tried.get(url, "") > limit:
                    continue
                elif pages >= LIVE_PRICE_MAX_PAGES:
                    break
                else:
                    pages += 1
                    art = fetch_article(url)
                    time.sleep(REQUEST_INTERVAL)
                    prices = ticket_prices(make_item(g, url, art)) if art["body"] else []
                    found[url] = prices
                    if not prices:
                        tried[url] = datetime.now().isoformat(timespec="seconds")
                if prices:
                    break
        # --live-prices のとき：公式記事から見つかった席で置きかえる（前に同じツアーのほかの日から写した席が残らないように）
        # ふだん：今ある席は消さずに、新しく見つかった席を足す
        if force and from_articles:
            merged_all = prices
            changed = sorted((p["name"], p["price"]) for p in merged_all) != sorted((p["name"], p["price"]) for p in before)
        else:
            merged_all = before + [p for p in prices if not any(b["name"] == p["name"] for b in before)]
            changed = len(merged_all) > len(before)
        if merged_all and changed:
            prices = merged_all[:10]
            patch_official_fields(creds, base_url, doc_id, {"ticketPrices": prices})
            priced.append({**ev, "ticketPrices": prices})
            n += 1
            print(f"  [チケット代] {ev.get('date')} [{g}] {title}：" + "、".join(f"{p['name']} {p['price']}円" for p in prices))
    left = sum(1 for _, v in lives if not v.get("ticketPrices")) - sum(1 for _, v in lives if not v.get("ticketPrices") and any(x.get("title") == v.get("title") and x.get("date") == v.get("date") for x in priced))
    with open(LIVE_PRICE_TRIED_PATH, "w", encoding="utf-8") as fp:
        json.dump(tried, fp, ensure_ascii=False, indent=1)
    print(f"チケット代：{n} 件の公演に値段を付けました（まだ見つからない公演 {left} 件・読んだ記事 {pages} 件）")
    return n


# ===== 書き間違いで2つになった公演を消す =====
TYPO_MAX_PAGES = 20   # 1回に読む記事の数の上限


def title_in_text(title: str, text: str) -> bool:
    """予定名（グループ名・かっこ・空白を除く）が、記事の文章に書かれているか"""
    t = unicodedata.normalize("NFKC", title or "")
    t = re.sub(r"=LOVE|≠ME|≒JOY|[「」『』【】]", "", t)
    t = normalize_text(t)
    return bool(t) and t in normalize_text(unicodedata.normalize("NFKC", text or ""))


def remove_live_typos(creds, base_url: str) -> int:
    """
    同じグループ・同じ日・同じ会場の公演が2つあり、片方の名前だけが記事に書かれていない
    （AIが「フライングジョイ」を「フラインギョウ」と書き間違えたなど）→ 書かれていない方を消す。
    """
    items, _ = read_bundle(creds, base_url)
    if not items:
        return 0
    today = datetime.now().strftime("%Y-%m-%d")
    lives = [(k, v) for k, v in items.items() if v.get("type") == "公演" and v.get("kind") != "news" and v.get("place")
             and str(v.get("date") or "") >= today and not NOT_LIVE_RE.search(v.get("title", ""))]
    removed, pages = 0, 0
    gone = set()
    for i, (ka, a) in enumerate(lives):
        for kb, b in lives[i + 1:]:
            if ka in gone or kb in gone or a.get("group") != b.get("group") or a.get("date") != b.get("date") \
                    or a.get("place") != b.get("place") or (a.get("time") and b.get("time") and a.get("time") != b.get("time")):
                continue
            urls = {a.get("sourceUrl", ""), b.get("sourceUrl", "")} - {""}
            if any(u not in _page_text_cache for u in urls):
                if pages >= TYPO_MAX_PAGES:
                    continue
                pages += len([u for u in urls if u not in _page_text_cache])
            ina = title_in_text(a.get("title", ""), page_text(a.get("sourceUrl", "")))
            inb = title_in_text(b.get("title", ""), page_text(b.get("sourceUrl", "")))
            if ina == inb:
                continue
            (kd, d), keep = ((kb, b), a) if ina else ((ka, a), b)
            delete_doc(creds, f"{base_url.split('/v1/', 1)[1]}/officialEvents/{kd}")
            gone.add(kd)
            removed += 1
            print(f"  [書き間違いを消しました] {d.get('date')} {d.get('title')}（正しくは「{keep.get('title')}」）")
    return removed


def make_video_id(v: dict) -> str:
    return "vidinfo_" + hashlib.sha256(f"{v['group']}|{normalize_text(v['name'])}".encode("utf-8")).hexdigest()[:20]


def make_cd_id(cd: dict) -> str:
    name = normalize_text(re.sub(r"[「『][^」』]*[」』]", "", cd["name"]))  # 曲名が付いていてもいなくても同じにする
    name = re.sub(r"両A面|ダブルA面|ニュー", "", name)  # 「12th両A面シングル」と「12thシングル」も同じ
    return "cdinfo_" + hashlib.sha256(f"{cd['group']}|{name}".encode("utf-8")).hexdigest()[:20]


def fill_from_sections(events: list, item: dict) -> int:
    """番号つきの見出しで並んだ予定のうち、events にない開催日のものを足す。足した数を返す"""
    if not events or any(e.get("kind") == "news" or e.get("applyOnly") for e in events):
        return 0
    have = {e["date"] for e in events}
    text = f"{item.get('rawText', '')}\n{item.get('bodyText', '')}"
    added = 0
    for spec in article_sections(item):
        if spec["dates"][0]["date"] in have:
            continue
        for ev in build_events_from_spec(item, spec, {}, text, []):
            print(f"    AIが落としていた予定を記事から足しました: {ev['date']} {ev['title']}")
            events.append(ev)
            added += 1
    events.sort(key=lambda e: e["date"])
    return added


def ask_again_for_missing(events: list, item: dict, prompt: str, article_text: str):
    """「開催日：」などの行にあるのに予定になっていない日を、一度だけAIに聞き直す"""
    if not events or any(e.get("applyOnly") or e["type"] in ("メディア出演", "配信") for e in events):
        return
    have = {e["date"] for e in events}
    missing = set()
    for line in (item.get("bodyText") or "").splitlines():
        m = EVENT_DATE_LINE_RE.match(line.translate(ZEN2HAN))
        ds = to_date_str(*m.groups(), item.get("postedDate", "")) if m else ""
        if ds and ds >= TODAY_STR and not any(e["date"] <= ds <= (e["end"] or e["date"]) for e in events):
            missing.add(ds)
    if not missing:
        return
    days = "、".join(sorted(missing))
    print(f"    予定になっていない開催日があるので、AIにもう一度聞きます: {days}")
    try:
        data = ai_generate_json(prompt + f"\n\n【重要】次の開催日の予定だけを、上と同じJSON形式で返してください：{days}\n")
        specs = data.get("events") if isinstance(data, dict) and data.get("is_event") else []
        for spec in specs if isinstance(specs, list) else []:
            if isinstance(spec, dict):
                events += [e for e in build_events_from_spec(item, spec, data, article_text, [])
                           if e["date"] in missing and e["date"] not in have]
    except Exception as e:
        print(f"    聞き直しに失敗したので、最初に取れた予定だけを使います: {e}")
    events.sort(key=lambda e: e["date"])


def share_applications(events: list):
    """
    同じ記事から取った、似た名前の予定どうしで申込を分け合う。
    AIが「1/19公演」と「1/20公演」を別々に返し、申込を片方にしか付けなかった場合のため。
    「1/11分」のように開催日が決まっている申込は、その開催日の予定にだけ付ける。
    """
    for ev in events:
        for other in events:
            if other is ev or different_kinds(ev["title"], other["title"]):
                continue
            common, shorter = title_similarity(ev["title"], other["title"])
            if not (shorter > 0 and common >= min(4, shorter) and common >= shorter * 0.6):
                continue
            for a in other.get("applications") or []:
                if a["end"] > ev["date"]:
                    continue  # 開催日より後の締切は付けない
                if a.get("eventDates") and ev["date"] not in a["eventDates"]:
                    continue  # 別の開催日向けの申込
                add_app(ev["applications"], a)
        ev["applications"].sort(key=lambda x: x["end"])


def build_events_from_spec(item: dict, spec: dict, data: dict, article_text: str, top_apps: list) -> list:
    """AIが返したイベント1つ分から、開催日ごとの予定を作る"""
    # 開催日のリスト。古い形式（date / end / time / place が1つだけ）にも対応する
    raw_dates = spec.get("dates")
    if not isinstance(raw_dates, list) or not raw_dates:
        raw_dates = [{"date": spec.get("date"), "end": spec.get("end"),
                      "time": spec.get("time"), "place": spec.get("place")}]

    title = clean_title(str(spec.get("title") or data.get("title") or item["rawText"]))[:120]
    if is_generic_event_title(title):
        # 「メディア出演」「イベント」のような種類の名前だけ → 記事のタイトルを使う
        title = clean_title(item.get("rawText") or title)[:120]
    # 振替・追加受付などの記事：新しいイベントではなく、元のイベントに申込情報を足すだけ
    apply_only = bool(spec.get("apply_only")) or bool(APPLY_ONLY_TITLE_RE.search(item.get("rawText", "")))
    if apply_only:
        title = APPLY_ONLY_WORDS_RE.sub("", title).strip() or title
    if NOT_EVENT_TITLE_RE.search(title) and not apply_only:
        print(f"    予定ではないので、お知らせとして残します: {title}")
        return []
    # 振替などの記事では、記事に出てくるメンバー（欠席した人など）を出演者にしない
    members_all = [] if apply_only else detect_members(item, title, spec.get("members"))
    apps_raw = spec.get("applications")
    apps = clean_applications(apps_raw) if apps_raw else top_apps
    posted = item.get("postedDate", "")
    checked = []  # (申込, 受付名が記事にあったか)
    for a in apps:
        a = {**a,
             "end": fix_year(a["end"], posted, a["name"]),
             "start": fix_year(a["start"], posted) if a["start"] else "",
             "eventDates": [fix_year(x, posted) for x in a.get("eventDates", [])],
             "source": item["sourceUrl"]}  # どの記事から取った申込か（画面のリンクに使う）
        if not date_in_article(a["end"], article_text):
            continue
        others = [x["name"] for x in apps if x["name"] != a["name"]]
        if not app_date_near_name(a, article_text, others):
            print(f"    申込「{a['name']}」の締切 {a['end']} が受付名の近くに書かれていないので外します")
            continue
        name_found = bool(token_positions(app_name_tokens(a["name"]), normalize_text(article_text)))
        checked.append((a, name_found))
    # 受付名が記事に見つからない申込は、同じ締切日を「記事に名前がある別の受付」が使っていたら外す
    # （例：記事には「FC最速先行受付 〜11/29」しかないのに、AIが「FC先行受付 〜11/29」も作った場合）
    applications = []
    for a, found in checked:
        if not found and any(f2 and b["end"] == a["end"] and b["name"] != a["name"] for b, f2 in checked):
            print(f"    申込「{a['name']}」は記事に名前がなく、締切 {a['end']} が別の受付と同じなので外します")
            continue
        applications.append(a)
    ev_type = normalize_type(str(spec.get("type") or data.get("type") or ""))

    events = []
    by_date = {}  # 日付 → その日の予定（同じ日の第1部・第2部などはまとめる）
    for d in raw_dates:
        if isinstance(d, str):
            d = {"date": d}
        if not isinstance(d, dict):
            continue
        date_str = str(d.get("date") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str):
            continue
        date_str = fix_year(date_str, item.get("postedDate", ""), title)
        if not date_in_article(date_str, article_text):
            print(f"    記事に書かれていない日付なので取り込みません: {date_str} {title}")
            continue
        end_str, period_end = check_end_date(date_str, str(d.get("end") or "").strip())
        # その日だけのメンバーが書かれていればそれを使う（本文に書かれている名前だけ）
        day_members = d.get("members")
        members = detect_members(item, title, day_members, use_head=False) if (day_members and not apply_only) else []
        day_time = str(d.get("time") or spec.get("time") or "").strip()

        day_place = str(d.get("place") or spec.get("place") or "").strip()
        if date_str in by_date:
            # 同じ日の別の部・別の放送局 → メンバーと「場所＋時刻」を足す
            ev0 = by_date[date_str]
            ev0["_dayMembers"] |= set(members)
            if (day_place, day_time) not in ev0["_slots"]:
                ev0["_slots"].append((day_place, day_time))
            continue

        ev = {
            "group": item["group"],
            "title": title,
            "date": date_str,
            "end": end_str,
            "time": day_time,
            "place": day_place,
            "type": ev_type,
            "members": members,
            "periodEnd": period_end,  # 長すぎる期間だったときの終了日（参考表示用）
            # この開催日の申込だけを付ける（開催日より後の締切や、別の開催日向けの受付は除く）
            "applications": [a for a in applications
                             if a["end"] <= date_str and (not a["eventDates"] or date_str in a["eventDates"])],
            "sourceUrl": item["sourceUrl"],
            "updatedAt": datetime.now(timezone.utc).isoformat(),
            "extractorVersion": EXTRACTOR_VERSION,
            "_dayMembers": set(members),
            "_slots": [(day_place, day_time)],
        }
        if apply_only:
            ev["applyOnly"] = "true"
        by_date[date_str] = ev
        events.append(ev)

    # テレビ・ラジオ・配信で、放送局ごとに放送日が並んでいる場合は、一番早い放送開始日の1件だけにする
    if ev_type in ("メディア出演", "配信") and events:
        all_places = [p for e in events for p, _ in e["_slots"] if p]
        if len(set(all_places)) > 1:
            events.sort(key=lambda e: e["date"])
            first = events[0]
            first_place, first_time = first["_slots"][0]
            if len(events) > 1 or len(first["_slots"]) > 1:
                print(f"    放送局ごとの日程は、一番早い放送開始日 {first['date']} の1件だけにしました: {title}")
            first["_slots"] = [(first_place, first_time)]
            first["place"] = f"{first_place} ほか" if first_place else "ほか"
            first["time"] = first_time
            events = [first]

    for ev in events:
        day = ev.pop("_dayMembers")
        # その日のメンバーがわかればそれを、わからなければイベント全体のメンバーを使う
        # その日のメンバーがわかっていても、予定名に書かれたメンバー（番組のホストなど）は必ず入れる
        if day and not apply_only:
            day |= find_member_names(title)
        ev["members"] = [m for m in ALL_MEMBERS if m in day] if day else members_all
        slots = ev.pop("_slots")
        if len(slots) > 1:
            places = {p for p, _ in slots}
            if len(places) == 1:
                # 同じ会場の第1部・第2部など → 会場は1つ、時刻を並べる
                ev["time"] = " ／ ".join(t for _, t in slots if t)
            else:
                # 放送局ごとに時刻が違う → 「局名 時刻」を並べる（例：TOKYO MX 22:00〜、BS11 24:00〜）
                ev["time"] = "、".join(f"{p} {t}".strip() for p, t in slots)
                ev["place"] = ""
    return events


YEAR_FIX_DAYS = 60  # 掲載日よりこの日数以上前の日付は、年の読み間違いとみなす


def fix_year(date_str: str, posted: str, label: str = "") -> str:
    """
    記事に年が書かれていないと、AIが年を間違えることがある（例：1月の予定を前の年にする）。
    掲載日より YEAR_FIX_DAYS 日以上前の日付は、1年後に直す。
    （終わったことの報告記事はお知らせ扱いなので、予定が掲載日よりずっと前になることはない）
    """
    if not posted or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", posted):
        return date_str
    try:
        d = date.fromisoformat(date_str)
        p = date.fromisoformat(posted)
    except ValueError:
        return date_str
    if (p - d).days >= YEAR_FIX_DAYS:
        try:
            fixed = d.replace(year=d.year + 1)
        except ValueError:  # 2/29 など
            return date_str
        if abs((fixed - p).days) < 400:
            print(f"    年を直しました：{date_str} → {fixed.isoformat()}（掲載日 {posted}）{label}")
            return fixed.isoformat()
    return date_str


GENERIC_EVENT_TITLE_RE = re.compile(
    r"^(?:メディア出演|メディア|出演|出演情報|イベント|公演|ライブ|配信|放送|発売|リリース|お知らせ|"
    r"テレビ出演|ラジオ出演|雑誌掲載|掲載|その他|予定|公式予定)$"
)


def is_generic_event_title(title: str) -> bool:
    """「メディア出演」のような、種類の名前だけで中身がわからない予定名か"""
    t = re.sub(r"[\s　「」『』【】\[\]()（）・:：]", "", title or "")
    return not t or bool(GENERIC_EVENT_TITLE_RE.match(t))


# 振替・追加受付などの記事（新しいイベントではない）
APPLY_ONLY_TITLE_RE = re.compile(r"振替|追加(?:応募|受付|販売)|再販|欠席|不参加")
# 予定名から取り除く言葉（元のイベント名にそろえるため）
APPLY_ONLY_WORDS_RE = re.compile(
    r"【[^】]*】|振替(?:対応|に関するご案内|について|のご案内)?|(?:の)?欠席|不参加|について|"
    + "|".join(re.escape(m) for m in ALL_MEMBERS)
)


ZEN2HAN = str.maketrans("０１２３４５６７８９／．－～（）", "0123456789/.-〜()")


def date_in_article(date_str: str, text: str) -> bool:
    """
    AIが返した日付（YYYY-MM-DD）が、記事に本当に書かれているかを確かめる。
    掲載日や想像で作られた日付を取り込まないため。
    例：2027-01-11 は「1月11日」「1/11」「2027.01.11」や、
        「1月8日（木）〜11日（日）」のような書き方なら OK。
    """
    try:
        y, m, d = date_str.split("-")
        y, m, d = int(y), int(m), int(d)
    except ValueError:
        return False
    t = re.sub(r"[\s\u3000]", "", (text or "").translate(ZEN2HAN))
    patterns = [
        rf"(?<!\d){m}月{d}日",
        rf"(?<!\d)0?{m}/0?{d}(?!\d)",
        rf"{y}[./-]0?{m}[./-]0?{d}(?!\d)",
        rf"(?<![\d.]){m:02d}\.{d:02d}(?!\d)",
    ]
    if any(re.search(p, t) for p in patterns):
        return True
    # 「1月9日・10日」「1月8日〜11日」のように、すぐ前の日付と同じ月で月が省略された日付
    if re.search(rf"(?<!\d){m}月\d{{1,2}}日(?:\([^)]*\))?[〜~・、,]{d}日", t):
        return True
    # 「1月8日〜11日」「1月8日〜1月11日」のような連続した期間の、間の日付（短い期間だけ）
    for a_str, b_str in re.findall(rf"(?<!\d){m}月(\d{{1,2}})日(?:\([^)]*\))?[〜~]+(?:{m}月)?(\d{{1,2}})日", t):
        a, b = int(a_str), int(b_str)
        if a <= d <= b and (b - a + 1) <= MAX_EVENT_DAYS:
            return True
    return False


def normalize_text(text: str) -> str:
    return re.sub(r"[\s\u3000]", "", (text or "").translate(ZEN2HAN))


def date_positions(date_str: str, t: str) -> list:
    """正規化した本文 t の中で、その日付が書かれている位置のリスト"""
    try:
        y, m, d = [int(x) for x in date_str.split("-")]
    except ValueError:
        return []
    patterns = [
        rf"(?<!\d){m}月{d}日",
        rf"(?<!\d)0?{m}/0?{d}(?!\d)",
        rf"{y}[./-]0?{m}[./-]0?{d}(?!\d)",
        rf"(?<![\d.]){m:02d}\.{d:02d}(?!\d)",
        rf"(?<!\d){m}月\d{{1,2}}日(?:\([^)]*\))?[〜~・、,]{d}日",
    ]
    pos = []
    for p in patterns:
        pos += [mt.start() for mt in re.finditer(p, t)]
    return sorted(pos)


APP_SECTION_MAX_CHARS = 600  # 受付の名前から締切日までの距離の上限（文字数）


def app_name_tokens(name: str) -> set:
    """受付の名前から、本文を探すときの手がかりになる言葉を作る"""
    name = normalize_text(name)
    tokens = {name, re.sub(r"(?:の)?(?:受付|応募|申込|申し込み)$", "", name)}
    tokens |= set(re.split(r"[・/／()（）]", name))
    return {tk for tk in tokens if len(tk) >= 2}


def token_positions(tokens: set, t: str) -> list:
    pos = []
    for tk in tokens:
        pos += [mt.start() for mt in re.finditer(re.escape(tk), t)]
    return sorted(set(pos))


def app_date_near_name(app: dict, text: str, other_names=()) -> bool:
    """
    申込の締切日が、その受付の名前のあと、次の別の受付の名前が出てくる前に書かれているかを確かめる。
    AIが別の受付の締切日を写してしまうのを防ぐため。
      例）「■FC最速先行受付 〜11/29」「■FC先行受付 〜12/13」なら、
          FC先行受付の締切が 11/29 になっていたら外す。
    受付の名前が記事に見つからない場合（AIが言い換えた場合）は、締切日が記事にあればよしとする。
    """
    t = normalize_text(text)
    date_pos = date_positions(app["end"], t)
    if not date_pos:
        return False
    my_tokens = app_name_tokens(app.get("name", ""))
    name_pos = token_positions(my_tokens, t)
    if not name_pos:
        return True  # 名前が見つからない → 日付があることだけで判断する
    # ほかの受付の名前（自分の名前の一部になっているものは除く）
    other_tokens = set()
    for n in other_names:
        for tk in app_name_tokens(n):
            if not any(tk in mt for mt in my_tokens):
                other_tokens.add(tk)
    other_pos = token_positions(other_tokens, t)
    for np_ in name_pos:
        # 次に別の受付の名前が出てくる位置（＝この受付の説明の終わり）
        boundary = min([op for op in other_pos if op > np_] + [np_ + APP_SECTION_MAX_CHARS])
        if any(np_ <= dp < boundary for dp in date_pos):
            return True
    return False


# 予定ではないお知らせの予定名（AIが予定として返してきても取り込まない）
NOT_EVENT_TITLE_RE = re.compile(
    r"特設サイト|サイト(?:を)?(?:公開|更新|オープン)|ブログ|壁紙|ボイス(?:公開|配信)?$|"
    r"開催しました|ありがとうございました|レポート公開|出演者変更|注意事項|お詫び"
)

EVENT_TYPES = ["公演", "イベント", "発売", "配信", "メディア出演"]


def normalize_type(t: str) -> str:
    """予定の種類を5つのどれかにそろえる"""
    t = t.strip()
    for name in EVENT_TYPES:
        if name in t:
            return name
    if re.search(r"握手|お話し|撮影|サイン|ミーグリ|トーク", t):
        return "イベント"
    if re.search(r"ライブ|コンサート|LIVE|ツアー", t, re.IGNORECASE):
        return "公演"
    if re.search(r"テレビ|TV|ラジオ|雑誌|メディア|番組", t, re.IGNORECASE):
        return "メディア出演"
    if re.search(r"グッズ|CD|リリース|販売|Blu-?ray|DVD|写真集", t, re.IGNORECASE):
        return "発売"
    return "イベント"


def app_name_key(name: str) -> str:
    """受付の名前の比較用（かっこの中・「チケット」「受付」などを除く）"""
    t = re.sub(r"[（(][^）)]*[）)]", "", name or "")
    t = re.sub(r"チケット|受付|申し?込み?|応募|の|\s", "", t)
    return t.lower()


def same_app(x: dict, a: dict) -> bool:
    """
    同じ受付とみなせるか。締切日・締切時刻・対象が同じで、名前の一部が重なっていれば同じ。
    （例：「FC最速先行(会員＋会員)チケット」と「FC最速先行」）
    """
    if x.get("end") != a.get("end") or (x.get("endTime") or "") != (a.get("endTime") or ""):
        return False
    if (x.get("target") or "") != (a.get("target") or ""):
        return False
    kx, ka = app_name_key(x.get("name", "")), app_name_key(a.get("name", ""))
    if not kx or not ka:
        return x.get("name") == a.get("name")
    return kx == ka or (min(len(kx), len(ka)) >= 2 and (kx in ka or ka in kx))


def add_app(apps: list, a: dict):
    """同じ受付がまだなければ足す（あれば、記事のリンクがある方を残す）"""
    for i, x in enumerate(apps):
        if same_app(x, a):
            if not x.get("source") and a.get("source"):
                apps[i] = a
            return
    apps.append(a)


def clean_applications(raw) -> list:
    """AIが返した申込情報を整える。締切日がわからないものは捨てる"""
    result = []
    if not isinstance(raw, list):
        return result
    date_re = re.compile(r"\d{4}-\d{2}-\d{2}")
    for a in raw:
        if not isinstance(a, dict):
            continue
        end = str(a.get("end") or "").strip()
        if not date_re.fullmatch(end):
            continue  # 締切がわからない申込は、カレンダーに出せないので捨てる
        start = str(a.get("start") or "").strip()
        if not date_re.fullmatch(start) or start > end:
            start = ""
        end_time = str(a.get("endTime") or "").strip()
        if not re.fullmatch(r"\d{1,2}:\d{2}", end_time):
            end_time = ""
        name = str(a.get("name") or "申込受付").strip()[:40]
        target = str(a.get("target") or "").strip()[:60]
        ev_dates = a.get("eventDates") if isinstance(a.get("eventDates"), list) else []
        ev_dates = sorted({str(x).strip() for x in ev_dates if date_re.fullmatch(str(x).strip())})
        app = {"name": name, "target": target, "start": start, "end": end, "endTime": end_time,
               "eventDates": ev_dates}
        add_app(result, app)
    return sorted(result, key=lambda x: x["end"])


def check_end_date(date_str: str, end_str: str):
    """
    終了日をチェックする。戻り値は (end, periodEnd)。
    - 形式がおかしい・開始日より前 → 終了日なし
    - MAX_EVENT_DAYS より長い → 申込期間などの取り違えとみなし、開始日だけの予定にする
    """
    if not end_str or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", end_str):
        return "", ""
    try:
        start = date.fromisoformat(date_str)
        end = date.fromisoformat(end_str)
    except ValueError:
        return "", ""
    days = (end - start).days + 1
    if days <= 1:
        return "", ""
    if days > MAX_EVENT_DAYS:
        return "", end_str
    return end_str, ""


TITLE_NOISE_WORDS = ["掲載", "決定", "就任", "発売", "発表", "開催", "出演", "配信", "放送",
                     "のお知らせ", "お知らせ", "について", "雑誌", "インタビュー", "公演"]


def normalize_title_key(title: str, group: str = "") -> str:
    """重複チェック用に、予定名から空白・記号・グループ名・よくある語尾を取り除く"""
    t = title or ""
    for g in list(MEMBERS.keys()) + ["=LOVE", "≠ME", "≒JOY", "イコラブ", "ノイミー", "ニアジョイ"]:
        t = t.replace(g, "")
    t = re.sub(r"[\s　「」『』【】\[\]()（）・、。,.!！?？〜~\-ー―:：/／]", "", t).lower()
    core = t
    for w in TITLE_NOISE_WORDS:
        core = core.replace(w, "")
    return core or t


def title_similarity(a: str, b: str):
    """予定名の似ている度合い（共通部分の長さ, 短い方の長さ）"""
    ka, kb = normalize_title_key(a), normalize_title_key(b)
    if not ka or not kb:
        return 0, 0
    m = SequenceMatcher(None, ka, kb).find_longest_match(0, len(ka), 0, len(kb))
    return m.size, min(len(ka), len(kb))


# イベントの種類を表す言葉（同じ記事の「お話し会」と「撮影会」を区別するため）
EVENT_KIND_WORDS = {
    "お話し会": r"お話し?会|トーク会|ミーグリ|ミート&グリート|ミート＆グリート",
    "握手会": r"握手会",
    "撮影会": r"撮影会|ツーショット|チェキ",
    "サイン会": r"サイン会",
    "ライブ": r"ライブ|LIVE|コンサート|公演|ツアー",
    "配信": r"配信|SHOWROOM",
    "発売": r"発売|リリース",
}


def event_kinds(title: str) -> set:
    t = title or ""
    return {k for k, pat in EVENT_KIND_WORDS.items() if re.search(pat, t, re.IGNORECASE)}


def different_kinds(a_title: str, b_title: str) -> bool:
    """両方にイベントの種類が書かれていて、それが1つも重ならないなら別のイベント"""
    ka, kb = event_kinds(a_title), event_kinds(b_title)
    # 「発売記念」の「発売」は種類としては弱いので、ほかの種類があるときは無視する
    if len(ka) > 1:
        ka.discard("発売")
    if len(kb) > 1:
        kb.discard("発売")
    return bool(ka) and bool(kb) and not (ka & kb)


def quoted_names(title: str) -> set:
    """予定名の『』「」に入っている作品名など"""
    return {normalize_title_key(x) for x in re.findall(r"[『「]([^』」]{2,})[』」]", title or "") if normalize_title_key(x)}


def different_works(a_title: str, b_title: str) -> bool:
    qa, qb = quoted_names(a_title), quoted_names(b_title)
    return bool(qa) and bool(qb) and not (qa & qb)


def is_same_event(a: dict, b: dict) -> bool:
    """
    同じ予定とみなすか。
    - 同じグループ・同じ日：同じ記事か、予定名がよく似ていれば同じ
    - 違うグループ・同じ日：予定名がほぼ同じなら同じ（3グループ合同イベントなど）
    """
    if a["date"] != b["date"]:
        return False
    if a.get("sourceUrl") != b.get("sourceUrl") and different_works(a["title"], b["title"]):
        return False  # 同じ日の「TVアニメ『A』」と「TVアニメ『B』」のように、作品名が違えば別の予定
    if different_kinds(a["title"], b["title"]):
        return False  # お話し会と撮影会のように種類が違えば、同じ記事・同じ日でも別の予定
    # 同じ記事・同じ日・同じ時間なら、予定名が違っても同じ予定（AIが名前をつけ損ねた場合など）
    if (a.get("sourceUrl") and a.get("sourceUrl") == b.get("sourceUrl")
            and (a.get("time") or "") and normalize_text(a.get("time")) == normalize_text(b.get("time"))):
        return True
    if is_generic_event_title(a["title"]) or is_generic_event_title(b["title"]):
        # 片方が「メディア出演」のような中身のない名前 → 同じ記事・同じ日なら同じ予定
        if a.get("sourceUrl") and a.get("sourceUrl") == b.get("sourceUrl"):
            return True
    common, shorter = title_similarity(a["title"], b["title"])
    if a["group"] == b["group"]:
        return shorter > 0 and common >= min(4, shorter) and common >= shorter * 0.6
    # グループが違うときは厳しめに判定する（たまたま同じ日の「握手会」をまとめないように）
    return shorter >= 8 and common >= shorter * 0.8


def merge_into(base: dict, other: dict):
    """重複した予定の情報（メンバー・時間・場所など）を base にまとめる"""
    if base.get("applyOnly") and not other.get("applyOnly"):
        # 先に保存したのが振替などの記事だった → 本来のイベントの情報で置き換え、申込だけ残す
        keep_apps = base.get("applications") or []
        for k in ["title", "type", "members", "time", "place", "end", "periodEnd", "sourceUrl", "group"]:
            base[k] = other.get(k, base.get(k))
        base.pop("applyOnly", None)
        base["applications"] = keep_apps
        other = {**other, "members": base["members"]}
    elif other.get("applyOnly"):
        # 振替などの記事 → 申込情報だけを足す（メンバー・予定名は変えない）
        other = {"group": base["group"], "members": base["members"],
                 "applications": other.get("applications") or []}
    if is_generic_event_title(base.get("title", "")) and not is_generic_event_title(other.get("title", "") or ""):
        base["title"] = other["title"]
    base["members"] = [m for m in ALL_MEMBERS if m in set(base["members"]) | set(other.get("members") or [])]
    if other["group"] != base["group"]:
        # 合同イベント：掲載グループをすべて記録しておく
        groups = base.get("groups") or [base["group"]]
        if other["group"] not in groups:
            groups.append(other["group"])
        base["groups"] = groups
    for k in ["time", "place", "end", "periodEnd"]:
        if not base.get(k) and other.get(k):
            base[k] = other[k]
    # 申込情報は両方を合わせる（同じ名前・同じ対象・同じ締切のものは1つに）
    apps = list(base.get("applications") or [])
    for a in other.get("applications") or []:
        add_app(apps, a)
    base["applications"] = sorted(apps, key=lambda x: x["end"])


def make_news(item: dict, data=None) -> dict:
    """
    予定にならない記事を「お知らせ」として残すためのデータ。
    カレンダーには出さないので開催日（date）は空にして、記事の掲載日だけを入れる。
    """
    title = clean_title(item.get("rawText") or (data or {}).get("title") or "")[:120]
    llm_members = (data or {}).get("members") if isinstance(data, dict) else None
    # 要約：AIのまとめがあればそれを、なければ本文の最初の部分を使う
    summary = str((data or {}).get("summary") or "").strip() if isinstance(data, dict) else ""
    if not summary:
        body = " ".join(l for l in (item.get("bodyText") or "").splitlines() if l.strip())
        summary = body[:100] + ("…" if len(body) > 100 else "")
    return {
        "kind": "news",
        "group": item["group"],
        "title": title,
        "date": "",
        "postedDate": item.get("postedDate", ""),
        "label": item.get("label", ""),
        "type": "お知らせ",
        "summary": summary[:200],
        "members": detect_members(item, title, llm_members),
        "sourceUrl": item["sourceUrl"],
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "extractorVersion": EXTRACTOR_VERSION,
    }


def make_news_id(news: dict) -> str:
    # お知らせは記事1つにつき1件なので、URLから作る
    return "news_" + hashlib.sha256(news["sourceUrl"].encode("utf-8")).hexdigest()[:20]


def load_cache() -> dict:
    if "--no-cache" in sys.argv or not os.path.exists(CACHE_PATH):
        return {}
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cache(cache: dict):
    tmp = CACHE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    os.replace(tmp, CACHE_PATH)


def article_hash(item: dict) -> str:
    """記事の内容（と読み取り方の版）から作る目印。内容が変われば違う値になる"""
    raw = f"{EXTRACTOR_VERSION}|{item.get('group')}|{item.get('rawText')}|{item.get('bodyText')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def review_is_due() -> bool:
    """今日の見直しをまだしていなければ True（--review を付けると、何度でもできる）"""
    if any(o in sys.argv for o in ("--only", "--reset", "--counts", "--no-cache")):
        return False  # 特別な実行のときは見直さない
    if "--review" in sys.argv:
        return True
    try:
        with open(REVIEW_STATE_PATH, "r", encoding="utf-8") as f:
            done = json.load(f).get("date") == TODAY_STR
    except Exception:
        done = False
    return not done and datetime.now().hour >= REVIEW_HOUR


def mark_review_done():
    with open(REVIEW_STATE_PATH, "w", encoding="utf-8") as f:
        json.dump({"date": TODAY_STR}, f)


def has_upcoming(items: list) -> bool:
    """これから開催する予定か、これから締切の申込があるか"""
    return any(max(ev.get("date") or "", ev.get("end") or "") >= TODAY_STR
               or any((a.get("end") or "") >= TODAY_STR for a in ev.get("applications") or [])
               for ev in items)


def has_missing_sections(items: list, item: dict) -> bool:
    """前回の結果に、「①〇〇 開催日：…」の予定の取りこぼしがあるか（AIは使わない）"""
    if not items or any(e.get("kind") == "news" or e.get("applyOnly") for e in items):
        return False
    have = {e["date"] for e in items}
    return any(sp["dates"][0]["date"] not in have for sp in article_sections(item))


def collect_review_items(source, visited: set, cache: dict, ai_left: int):
    """
    見直す記事のうち、読み直しが必要なものだけを返す。戻り値は (記事のリスト, AIで読む記事の数)。
    文章が前回と同じ記事は、ここで終わり（AIもFirestoreも使わない）。
    """
    urls = [u for u, c in cache.items()
            if u.startswith(source["base"] + "/") and NEWS_DETAIL_RE.search(u)
            and u not in visited and has_upcoming(c.get("items") or [])]
    urls.sort(key=lambda u: cache[u].get("at", ""))  # 前に読んでから時間がたっている記事を先に
    if urls:
        print(f"[{source['group']}] 1日1回の見直し：これから予定がある記事 {len(urls)} 件を確認します")
    items, ai_count, postponed = [], 0, 0
    for url in urls:
        visited.add(url)
        art = fetch_article(url)
        time.sleep(REQUEST_INTERVAL)
        if not art["body"]:
            continue  # 読めなかった → 今の予定をそのまま残す
        item = make_item(source["group"], url, art)
        if cache[url].get("hash") == article_hash(item):
            with contextlib.redirect_stdout(io.StringIO()):  # ここでは確かめるだけなので、表示しない
                wrong = correct_results(copy.deepcopy(cache[url]["items"]), item)
            if wrong or has_missing_sections(cache[url]["items"], item):
                items.append(item)
            continue
        if ai_count >= ai_left:
            postponed += 1
            continue
        print(f"    前回から文章が変わっています: {art['title']}")
        items.append(item)
        ai_count += 1
    if urls:
        print(f"[{source['group']}] 見直しの結果：AIで読み直す記事 {ai_count} 件"
              + (f"（上限のため {postponed} 件は明日に回します）" if postponed else ""))
    return items, ai_count


def collect_catchup_items(source, visited: set, cache: dict) -> list:
    """
    一覧をさかのぼって、まだ一度も読んでいない記事を読む。
    前に「お知らせ」になった出演情報も、放送日を読み落としていないか確かめ直す（AIは使わない）。
    """
    listed = collect_article_urls(source, CATCHUP_PAGES * 10, CATCHUP_PAGES)
    unread = [u for u in listed if u not in cache and u not in visited]
    recheck = [u for u, c in cache.items()
               if u.startswith(source["base"] + "/") and u not in visited and c.get("items")
               and all(e.get("kind") == "news" and MEDIA_TITLE_RE.search(e.get("title") or "") for e in c["items"])]
    if unread or recheck:
        print(f"[{source['group']}] さかのぼって確認：まだ読んでいない記事 {len(unread)} 件"
              + (f"（今日は {CATCHUP_MAX} 件まで）" if len(unread) > CATCHUP_MAX else "")
              + f"・お知らせになっていた出演情報 {len(recheck)} 件")
    items = []
    for url in unread[:CATCHUP_MAX] + recheck:
        visited.add(url)
        art = fetch_article(url)
        time.sleep(REQUEST_INTERVAL)
        if not art["body"]:
            continue
        item = make_item(source["group"], url, art)
        if url in cache and not media_specs(item):
            continue  # 放送日が書かれていない出演情報 → お知らせのまま
        items.append(item)
    return items


def delete_news_doc(creds, base_url: str, url: str):
    """お知らせだった記事が予定になったとき、古いお知らせを消す"""
    delete_doc(creds, f"{base_url.split('/v1/', 1)[-1]}/officialEvents/{make_news_id({'sourceUrl': url})}")


def make_doc_id(ev):
    # URLは入れない（一覧ページと記事ページで同じ予定が二重に保存されるのを防ぐ）
    raw = f"{ev['group']}|{ev['date']}|{normalize_title_key(ev['title'], ev['group'])}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def upcoming_source_urls(creds, base_url: str) -> set:
    """これからの予定（今日以降）が作られた公式記事のURL"""
    today = datetime.now().strftime("%Y-%m-%d")
    headers = {"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"}
    body = {"structuredQuery": {"from": [{"collectionId": "officialEvents"}],
                                "where": {"fieldFilter": {"field": {"fieldPath": "date"}, "op": "GREATER_THAN_OR_EQUAL",
                                                          "value": {"stringValue": today}}},
                                "select": {"fields": [{"fieldPath": "sourceUrl"}]}}}
    resp = requests.post(f"{base_url}:runQuery", headers=headers, json=body, timeout=60)
    resp.raise_for_status()
    count_reads(sum(1 for r in resp.json() if "document" in r))
    return {doc_field(r["document"], "sourceUrl") for r in resp.json() if "document" in r} - {""}


# ===== 利用者からの「間違いを報告」 =====
REPORTS_PATH = os.path.join(BASE_DIR, "報告一覧.txt")


def collect_reports(creds, base_url: str) -> int:
    """
    アプリの「間違いを報告」で送られた報告を集めて、報告一覧.txt に書き足す。
    報告は各利用者の users/{uid}/reports に入っている。書き足したものは消す（毎回読む数を増やさないため）
    """
    headers = {"Authorization": f"Bearer {creds.token}", "Content-Type": "application/json"}
    body = {"structuredQuery": {"from": [{"collectionId": "reports", "allDescendants": True}], "limit": 200}}
    resp = requests.post(f"{base_url}:runQuery", headers=headers, json=body, timeout=30)
    resp.raise_for_status()
    docs = [r["document"] for r in resp.json() if "document" in r]
    count_reads(len(docs))
    if not docs:
        return 0
    lines = []
    for d in sorted(docs, key=lambda d: doc_field(d, "at")):
        f = {k: from_firestore_value(v) for k, v in d.get("fields", {}).items()}
        lines.append(f"[{f.get('at', '')}] {f.get('date', '')} {f.get('title', '')}\n"
                     f"    内容：{f.get('reason', '')} {f.get('text', '')}\n"
                     f"    記事：{f.get('sourceUrl', '')}\n    予定ID：{f.get('eventId', '')}")
    with open(REPORTS_PATH, "a", encoding="utf-8") as fp:
        fp.write("\n".join(lines) + "\n")
    for d in docs:
        requests.delete(f"https://firestore.googleapis.com/v1/{d['name']}", headers=headers, timeout=20)
    print(f"利用者からの報告が {len(docs)} 件届きました → {REPORTS_PATH}")
    for line in lines:
        print("  " + line.replace("\n", "\n  "))
    return len(docs)


def get_only_url() -> str:
    """--only 記事のURL で指定されたURL。なければ空"""
    if "--only" not in sys.argv:
        return ""
    i = sys.argv.index("--only") + 1
    return sys.argv[i].split("#")[0] if i < len(sys.argv) else ""


def main():
    # python fetch_official_events.py --test 記事のURL
    # → Firestoreには保存せず、記事から読み取った本文と予定を画面に表示するだけ
    if "--test" in sys.argv:
        url = sys.argv[sys.argv.index("--test") + 1]
        group = next((s["group"] for s in SOURCES if url.startswith(s["base"])), None)
        group = group or next((p["group"] for p in EXTRA_PAGES if p["url"] == url), None)
        if "--group" in sys.argv:
            group = sys.argv[sys.argv.index("--group") + 1]
        if not group:
            print("グループがわかりません。--group ≒JOY のように指定してください。")
            return
        art = fetch_article(url)
        print("=== 記事タイトル ===\n" + art["title"])
        print(f"=== 掲載日 / 分類 ===\n{art['postedDate']} / {art['label']}")
        print("=== 読み取った本文 ===\n" + art["body"])
        if art["links"]:
            print("=== 本文中のリンク（自動で読む対象） ===\n" + "\n".join(art["links"]))
        item = {"group": group, "sourceUrl": url, "rawText": art["title"],
                "postedDate": art["postedDate"], "label": art["label"], "bodyText": art["body"]}
        print("=== チケット代 ===\n" + ("、".join(f"{p['name']} {p['price']}円" for p in ticket_prices(item)) or "（見つかりません）"))
        campaign = cd_campaign(item)
        if campaign:
            print(f"=== 応募コース（{campaign['name']}） ===")
            for c in campaign["courses"]:
                kind = f"【{c['pool']}】" if c["pool"] else ""
                print(f"{kind}{c['name']} … 1口 {c['need']}枚・締切 {c['deadline'] or '不明'} {c['time']}")
        print("=== 取り出した予定 ===")
        if load_gemini_key():
            print("（読み取りに使うAI：Gemini API）")
        else:
            print(f"（読み取りに使うAI：Ollama {OLLAMA_MODEL}）")
            print(f"  ※Gemini の APIキーが見つかりませんでした。次のファイルを探しました：\n    {GEMINI_KEY_PATH}")
            others = [n for n in os.listdir(BASE_DIR) if "gemini" in n.lower()]
            if others:
                print("  このフォルダにある、名前に gemini が入ったファイル：" + "、".join(others))
        results, _ = read_article(item)
        if results is None:
            print("読み取りに失敗しました。")
            return
        for ev in results:
            who = "、".join(ev["members"]) if ev["members"] else "グループ全体"
            if ev.get("kind") == "news":
                print(f"[お知らせ] 掲載日 {ev['postedDate'] or '不明'} {ev['title']} 〈{who}〉")
                continue
            print(f"{ev['date']} {ev['title']} 〈{who}〉 {ev['time']} {ev['place']}")
            for a in ev["applications"]:
                print(f"    申込：{a['name']} {a['start'] or ''}〜{a['end']} {a['endTime']}")
        return

    # python fetch_events.py --only 記事のURL
    # → その記事だけをAIで読み直して、Firestoreに保存する（ほかの記事は読まない・消さない）
    only_url = get_only_url()
    if "--only" in sys.argv:
        if not any(only_url.startswith(s["base"] + "/") for s in SOURCES):
            print("--only のあとに、公式ニュースの記事のURLを書いてください。")
            return
        if "--reset" in sys.argv:
            print("--only と --reset は一緒に使えません（ほかの予定が全部消えてしまうため）。")
            return

    if not os.path.exists(SERVICE_ACCOUNT_PATH):
        print(f"秘密鍵が見つかりません: {SERVICE_ACCOUNT_PATH}")
        return

    creds, base_url = get_firestore_client_info()

    # 最後に（途中で止まっても）、変えた予定を「束」に反映する
    def _save_bundle():
        try:
            write_bundle(creds, base_url, force="--reset" in sys.argv or "--bundle" in sys.argv)
        except Exception as e:  # 束が作れなくても、予定そのものは保存済み
            print(f"  [予定の束] 保存できませんでした（次の実行でやり直します）: {e}")
    atexit.register(_save_bundle)
    atexit.register(lambda: print(f"  [Firestore] この実行での読み取り：約{FS_READS[0]}回（無料枠は1日5万回）"))

    # 利用者からの「間違いを報告」を集める（あれば 報告一覧.txt に書き足す）
    # GitHub で自動実行するとき（SKIP_REPORTS=1）は集めない。ログはだれでも見られるため。
    # → パソコンで python fetch_events.py --reports を実行すると、報告だけを集める
    if os.environ.get("SKIP_REPORTS") != "1" or "--reports" in sys.argv:
        try:
            n = collect_reports(creds, base_url)
            if "--reports" in sys.argv and not n:
                print("新しい報告はありませんでした。")
        except Exception as e:
            print(f"報告の確認に失敗しました（次の実行でやり直します）: {e}")
    if "--reports" in sys.argv:
        return

    # python fetch_events.py --goods-dump
    # → 読んだグッズの一覧（商品名・値段・画像のURL・本文）を表示するだけ（見直し用）
    if "--goods-dump" in sys.argv:
        for u, st in load_json(GOODS_STATE_PATH, {}).items():
            print(f"===== [{st.get('group')}] {st.get('title')} {st.get('postedDate')} {u}")
            print("  画像: " + " ".join(st.get("images") or []))
            for x in st.get("items") or []:
                print(f"  - {x.get('name')} / {x.get('price')}円 / {x.get('from')} / {'要確認' if x.get('check') else ''}")
            print("  本文: " + (st.get("body") or "")[:2500].replace("\n", " / "))
        return

    # python fetch_events.py --goods-backfill
    # → これまでのグッズ販売のお知らせ（各グループの新しい方から60記事の中）を読んで、グッズの一覧に入れる
    if "--goods-backfill" in sys.argv:
        ids = set()
        for src in SOURCES:
            urls = collect_article_urls(src, max_articles=get_number_option("--goods-backfill", 60), max_pages=8)
            print(f"[{src['group']}] {len(urls)} 記事の題名を確かめます")
            for u in urls:
                art = fetch_article(u)
                time.sleep(REQUEST_INTERVAL)
                item = make_item(src["group"], u, art)
                if art["body"] and is_goods_article(item):
                    print(f"  グッズのお知らせ：{art['title']}")
                    try:
                        handle_goods(creds, base_url, item, ids)
                    except Exception as e:
                        print(f"  読み取りに失敗しました: {e}")
        apply_goods_fixes(creds, base_url)
        export_goods_review()
        return

    # python fetch_events.py --live-prices
    # → 2025年8月からの公演で、チケット代がまだないものを探して付けるだけ（ニュースは読まない）
    if "--live-prices" in sys.argv:
        fill_live_prices(creds, base_url, force=True)
        return

    # python fetch_events.py --check
    # → これからの予定の記事を全部読み直して、記事と食い違いがないか確かめる（AIは使わない）
    check_urls = set()
    if "--check" in sys.argv:
        check_urls = upcoming_source_urls(creds, base_url)
        print(f"ファクトチェック：これからの予定の記事 {len(check_urls)} 件を見直します")

    # python fetch_official_events.py --reset で、今ある公式予定を全部消してから取り直す
    if "--reset" in sys.argv:
        n = delete_all_official_events(creds, base_url)
        print(f"既存の公式予定を {n} 件削除しました。")

    cache = load_cache()
    ai_used = 0
    cache_used = 0
    total_saved = 0
    total_news = 0
    saved = []  # (doc_id, ev) 今回保存した予定
    news_ids = set()  # 今回保存したお知らせ
    url_event_count = {}  # 記事URL → 今回その記事から取れた予定の数
    url_body_ok = set()   # 本文をきちんと読めた記事URL
    visited = set()    # 読んだページ（同じページを2回読まないため）

    changed_texts = {}  # 前回から文章が変わった記事URL → 今の文章（なくなった日付の予定を消すため）
    review = review_is_due()
    review_ai_left = REVIEW_MAX_AI

    counts = get_group_counts()
    for src in SOURCES:
        if counts and src["group"] not in counts:
            print(f"[{src['group']}] 今回は --counts に入っていないので読みません。")
            continue
        if only_url:
            if not only_url.startswith(src["base"] + "/"):
                continue
            art = fetch_article(only_url)
            candidates = [make_item(src["group"], only_url, art)] if art["body"] else []
        elif "--check" in sys.argv:
            candidates = []
            for url in sorted(u for u in check_urls if u.startswith(src["base"] + "/")):
                art = fetch_article(url)
                if art["body"]:
                    candidates.append(make_item(src["group"], url, art))
                time.sleep(REQUEST_INTERVAL)
        else:
            candidates = fetch_candidate_items(src, visited)
            if review:
                extra, used = collect_review_items(src, visited, cache, review_ai_left)
                candidates += extra
                candidates += collect_catchup_items(src, visited, cache)
                review_ai_left -= used
        print(f"[{src['group']}] 候補件数: {len(candidates)}")
        start_time = time.time()
        for n, item in enumerate(candidates, 1):
            # 進み具合と、残り時間の目安を表示する
            elapsed = time.time() - start_time
            if n > 1:
                remain_min = elapsed / (n - 1) * (len(candidates) - n + 1) / 60
                print(f"[{src['group']}] AIで読み取り中… {n}/{len(candidates)}（残り約{remain_min:.0f}分）")
            else:
                print(f"[{src['group']}] AIで読み取り中… {n}/{len(candidates)}")
            url_event_count.setdefault(item["sourceUrl"], 0)
            if len(item.get("bodyText", "")) >= MIN_BODY_CHARS:
                url_body_ok.add(item["sourceUrl"])
            # シングルの応募コースが書かれた記事なら、家計簿の「CDの応募券」で選べるようにする
            campaign = cd_campaign(item)
            if campaign:
                cd_id = make_cd_id(campaign)
                news_ids.add(cd_id)
                patch_official_fields(creds, base_url, cd_id, campaign)  # 先に読んだ値段は残す
                print(f"  [応募コース] {campaign['name']}（{len(campaign['courses'])}コース）")
            # シングルの発売のお知らせなら、種類ごとの値段を入れる（家計簿で種類を選ぶと金額が入る）
            prices = cd_prices(item)
            if prices:
                cd_id = make_cd_id(prices)
                news_ids.add(cd_id)
                patch_official_fields(creds, base_url, cd_id, prices)  # 応募コースは残す
                print(f"  [CDの値段] {prices['name']}：" + "、".join(f"{t['name']} {t['price']}円" for t in prices["types"]))
            # ライブBlu-ray・DVDの発売のお知らせなら、家計簿で選べるように値段を入れる
            video = video_prices(item)
            if video:
                vid_id = make_video_id(video)
                news_ids.add(vid_id)
                patch_official_fields(creds, base_url, vid_id, video)
                print(f"  [Blu-ray・DVDの値段] {video['name']}：" + "、".join(f"{t['name']} {t['price']}円" for t in video["types"]))
            # グッズ販売のお知らせなら、商品と値段を読む（家計簿でグッズ名を入れると候補に出る）
            try:
                handle_goods(creds, base_url, item, news_ids, force=bool(only_url))
            except Exception as e:
                print(f"  グッズの確認に失敗しました（次の実行でやり直します）: {e}")
            # 前回と同じ内容の記事なら、AIを使わずに前回の結果を使う
            h = article_hash(item)
            cached = cache.get(item["sourceUrl"])
            was_news = bool(cached) and any(e.get("kind") == "news" for e in cached.get("items") or [])
            if cached and cached.get("hash") == h and not only_url:
                results = copy.deepcopy(cached["items"])
                cache_used += 1
                print("    （前回から変わっていない記事なので、AIは使いません）")
                if fill_from_sections(results, item) + fill_from_media(results, item) + correct_results(results, item) + fact_check(results, item):
                    cached["items"] = copy.deepcopy(results)
                    save_cache(cache)
            else:
                results, by_ai = read_article(item)
                if results is None:
                    continue  # 読み取りに失敗 → 次の実行でやり直す
                ai_used += by_ai
                if cached and len(item["bodyText"]) < ARTICLE_MAX_CHARS:  # 途中で切れた文章では判断しない
                    changed_texts[item["sourceUrl"]] = f"{item['rawText']}\n{item['bodyText']}"
                cache[item["sourceUrl"]] = {"hash": h, "items": copy.deepcopy(results),
                                            "at": datetime.now().isoformat(timespec="seconds")}
                save_cache(cache)
            if was_news and not any(e.get("kind") == "news" for e in results):
                delete_news_doc(creds, base_url, item["sourceUrl"])
            # ライブのチケット代が書かれていれば、公演の予定に付ける（家計簿で公演を選ぶと値段が入る）
            tickets = ticket_prices(item)
            if tickets:
                for ev in results:
                    if ev.get("type") == "公演" and ev.get("kind") != "news":
                        ev["ticketPrices"] = tickets
            # 1つの記事から、開催日ごとに複数の予定が返ってくる
            for ev in results:
                url_event_count[item["sourceUrl"]] += 1
                if ev.get("kind") == "news":
                    news_id = make_news_id(ev)
                    news_ids.add(news_id)
                    upsert_official_event(creds, base_url, news_id, ev)
                    total_news += 1
                    print(f"  [お知らせ] {ev['postedDate'] or '掲載日不明'} [{ev['group']}] {ev['title']}")
                    continue
                dup = next(((i, e) for i, e in saved if is_same_event(e, ev)), None)
                if dup:
                    # 重複 → 先に保存した予定に情報をまとめて上書き
                    dup_id, dup_ev = dup
                    merge_into(dup_ev, ev)
                    if ev.get("ticketPrices") and not dup_ev.get("ticketPrices"):
                        dup_ev["ticketPrices"] = ev["ticketPrices"]
                    upsert_official_event(creds, base_url, dup_id, dup_ev)
                    print(f"  [重複をまとめました] {ev['title']} → {dup_ev['title']}")
                    continue
                doc_id = make_doc_id(ev)
                saved.append((doc_id, ev))
                if ev["periodEnd"]:
                    print(f"  [期間が長すぎるため開始日のみ] {ev['date']}〜{ev['periodEnd']} {ev['title']}")
                upsert_official_event(creds, base_url, doc_id, ev)
                total_saved += 1
                who = "、".join(ev["members"]) if ev["members"] else "グループ全体"
                print(f"  [登録/更新] {ev['date']} [{ev['group']}] {ev['title']} 〈{who}〉 ({ev['sourceUrl']})")

    # 値段がまだない公演に、チケット代を付ける（見つからなかった記事は7日ごとに読み直す）
    if not only_url:
        try:
            fill_live_prices(creds, base_url)
        except Exception as e:
            print(f"チケット代の確認に失敗しました（次の実行でやり直します）: {e}")
        try:
            remove_live_typos(creds, base_url)
        except Exception as e:
            print(f"公演の書き間違いの確認に失敗しました（次の実行でやり直します）: {e}")

    try:
        apply_goods_fixes(creds, base_url)
        if review or "--goods-export" in sys.argv:
            export_goods_review()
    except Exception as e:
        print(f"グッズの見直しの準備に失敗しました（次の実行でやり直します）: {e}")

    print(f"完了：予定 {total_saved} 件・お知らせ {total_news} 件を Firestore に反映しました。"
          f"（AIで読んだ記事 {ai_used} 件・前回の結果を使った記事 {cache_used} 件）")

    if review:
        mark_review_done()
        try:
            # 公式スケジュールの最近の分も更新する（collect_history.py で全部集めたあとだけ動く）
            import collect_history
            collect_history.update_recent(creds, base_url)
        except ImportError:
            pass  # collect_history.py を置いていない
        except Exception as e:
            print(f"公式スケジュールの更新に失敗しました（明日もう一度試します）: {e}")
    if only_url:
        return  # 1記事だけの読み直しでは、片付けはしない

    # 間違って保存された予定を、慎重に片付ける。
    # 判断に使うのは「本文をきちんと読めて、しかも予定が1件以上取れた記事」だけ。
    # サイトのデザインが変わって読み取りに失敗した記事は、予定が0件になるので判断から外れる。
    reliable_urls = {u for u in url_body_ok if url_event_count.get(u, 0) > 0}
    if not reliable_urls:
        print("きちんと読めた記事がなかったので、片付けはしませんでした。")
        return
    print("見つからなくなった予定を確認しています…")
    n = cleanup_stale_events(creds, base_url, {i for i, _ in saved} | news_ids, reliable_urls, changed_texts)
    print(f"片付け完了：{n} 件を削除しました。")


LOCK_PATH = os.path.join(BASE_DIR, "fetch_events.lock")
# ロックファイルがこれより古ければ、前回の実行が途中で強制終了したとみなして無視する
LOCK_STALE_HOURS = 12


def acquire_lock() -> bool:
    """二重起動を防ぐ。すでに実行中なら False を返す"""
    if os.path.exists(LOCK_PATH):
        age_hours = (time.time() - os.path.getmtime(LOCK_PATH)) / 3600
        if age_hours < LOCK_STALE_HOURS:
            print(f"前回の実行がまだ続いているので、今回はスキップします（{age_hours:.1f}時間前に開始）。")
            return False
        print("古いロックファイルが残っていたので削除して続けます。")
    with open(LOCK_PATH, "w", encoding="utf-8") as f:
        f.write(f"{os.getpid()} {datetime.now().isoformat()}")
    return True


if __name__ == "__main__":
    print(f"===== 開始：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} =====")
    if "--test" in sys.argv or "--reports" in sys.argv:
        main()  # 記事1件のテスト・報告集めは、実行中の処理とぶつからないのでロックしない
    elif acquire_lock():
        try:
            main()
        finally:
            if os.path.exists(LOCK_PATH):
                os.remove(LOCK_PATH)
    print(f"===== 終了：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} =====")