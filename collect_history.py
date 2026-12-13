"""
公式サイトの「SCHEDULE」から、今までの予定を全部集めて Firestore に入れる。

  python collect_history.py          … 全部集める（1回だけでよい。途中で止まっても、もう一度実行すれば続きから）
  python collect_history.py --test   … 保存せずに、各グループの1か月分だけ読んで表示する

・AI（Gemini・Ollama）は使わない。
・fetch_events.py と同じフォルダに置いて使う。
・1年分を1つのデータにまとめて保存するので、アプリを開いても無料枠をほとんど使わない。
・全部集めたあとは、fetch_events.py が1日1回、先月〜2か月先の分だけを自動で更新する。
"""
import json
import os
import re
import sys
import time
from datetime import date, datetime, timezone

import fetch_events as fe

HISTORY_PATH = os.path.join(fe.BASE_DIR, "history_cache.json")  # 読み終わった月を覚えておくファイル
# グループの短い名前と、読み始める月（これより前は公式サイトに予定がない）
TARGETS = {"＝LOVE": ("love", "2017-04"), "≠ME": ("me", "2019-01"), "≒JOY": ("joy", "2022-03")}
MONTHS_AHEAD = 2         # 今月から何か月先まで読むか
SKIP_CATEGORIES = {"誕生日"}  # お誕生日はアプリ側で出しているので入れない
MAX_DOC_BYTES = 700_000  # Firestore の1件の上限（約1MB）を超えないように、大きければ分ける


def add_month(ym: str, n: int) -> str:
    t = int(ym[:4]) * 12 + int(ym[5:7]) - 1 + n
    return f"{t // 12}-{t % 12 + 1:02d}"


def month_range(start: str, end: str) -> list:
    result = []
    while start <= end:
        result.append(start)
        start = add_month(start, 1)
    return result


def parse_month(soup, ym: str) -> list:
    """1か月分の一覧ページ → [[日(2けた), 分類, 題名, 番号], …]"""
    year_el, month_el = soup.select_one("span.year"), soup.select_one("span.month")
    shown = f"{year_el.get_text(strip=True)}-{int(month_el.get_text(strip=True)):02d}" if year_el and month_el else ""
    if shown != ym:
        raise RuntimeError(f"{ym} のページを開いたのに「{shown or '年月なし'}」が表示されました（サイトの作りが変わった可能性があります）")
    rows = []
    for box in soup.select("li.schedule_entry_box"):
        day = box.select_one("span.md")
        day = re.search(r"\d+", day.get_text()) if day else None
        if not day:
            continue
        date(int(ym[:4]), int(ym[5:7]), int(day.group()))  # ありえない日付なら、ここでエラーになる
        for a in box.select('a[href*="/schedule/detail/"]'):
            num = re.search(r"/schedule/detail/(\d+)", a["href"])
            title = a.select_one("p.tit")
            cat = a.select_one('span[class^="cat"]')
            if not num or not title:
                continue
            cat = cat.get_text(strip=True) if cat else "その他"
            text = " ".join(title.get_text(" ", strip=True).split())
            if text and cat not in SKIP_CATEGORIES:
                row = [f"{int(day.group()):02d}", cat, text, int(num.group(1))]
                if row not in rows:
                    rows.append(row)
    return rows


def read_month(group: str, ym: str) -> list:
    base = next(s["base"] for s in fe.SOURCES if s["group"] == group)
    soup = fe.get_soup(f"{base}/schedule/list/{ym[:4]}/{ym[5:7]}/")
    time.sleep(fe.REQUEST_INTERVAL)
    return parse_month(soup, ym)


def load_history() -> dict:
    if os.path.exists(HISTORY_PATH):
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"months": {}, "saved": {}, "complete": False}


def save_history(h: dict):
    tmp = HISTORY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(h, f, ensure_ascii=False)
    os.replace(tmp, HISTORY_PATH)


def year_rows(h: dict, group: str, year: str) -> list:
    """1年分を [[月日(4けた), 分類, 題名, 番号], …] にまとめる"""
    rows = []
    for ym in sorted(h["months"].get(group, {})):
        if ym.startswith(year):
            rows += [[ym[5:7] + d, cat, title, num] for d, cat, title, num in h["months"][group][ym]]
    return rows


def split_rows(rows: list) -> list:
    """保存する文字列（大きすぎるときは2つ以上に分ける）"""
    data = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    if len(data.encode("utf-8")) <= MAX_DOC_BYTES or len(rows) < 2:
        return [data]
    half = len(rows) // 2
    return split_rows(rows[:half]) + split_rows(rows[half:])


def upload_years(h: dict, creds, base_url: str, years) -> int:
    """前回から変わった年だけを保存する"""
    count = 0
    for group, year in sorted(years):
        rows = year_rows(h, group, year)
        parts = split_rows(rows)
        doc_id = f"archive_{TARGETS[group][0]}_{year}"
        if h["saved"].get(doc_id) == parts or (not rows and doc_id not in h["saved"]):
            continue
        # 2つ目以降を先に保存する（1つ目に書いた parts の数だけ、アプリが続きを読むため）
        for i in range(len(parts) - 1, -1, -1):
            # 「date」という項目を入れないことで、アプリを開いたときの一括読み込みに含まれないようにしている
            fe.upsert_official_event(creds, base_url, doc_id if i == 0 else f"{doc_id}_{i + 1}", {
                "kind": "archive", "group": group, "year": year, "parts": len(parts), "data": parts[i],
                "updatedAt": datetime.now(timezone.utc).isoformat()})
        h["saved"][doc_id] = parts
        save_history(h)
        count += 1
        print(f"  [保存] {group} {year}年：{len(rows)} 件")
    return count


def refresh(h: dict, group: str, ym: str) -> bool:
    """1か月分を読み直す。変わっていたら True"""
    old = h["months"].setdefault(group, {}).get(ym)
    new = read_month(group, ym)
    if old and len(old) > 5 and not new:
        print(f"  {group} {ym}：急に0件になったので、前のデータを残します")
        return False
    h["months"][group][ym] = new
    return new != old


def update_recent(creds, base_url: str):
    """fetch_events.py から1日1回呼ばれる。先月〜2か月先だけを読み直す"""
    h = load_history()
    if not h.get("complete"):
        return  # まだ全部集めていない（途中のデータで上書きしないため、何もしない）
    this = fe.TODAY_STR[:7]
    print("公式スケジュールの最近の分を確認しています…")
    changed = set()
    for group in TARGETS:
        # しばらく実行していなかったときは、抜けている月もまとめて読む
        last = max(h["months"][group])
        start = min(add_month(this, -1), add_month(last, 1 - MONTHS_AHEAD - 1))
        for ym in month_range(start, add_month(this, MONTHS_AHEAD)):
            if refresh(h, group, ym):
                changed.add((group, ym[:4]))
    save_history(h)
    n = upload_years(h, creds, base_url, changed)
    print(f"公式スケジュール：{'変わったところを保存しました' if n else '変わっていませんでした'}")


def collect_all():
    if not os.path.exists(fe.SERVICE_ACCOUNT_PATH):
        print(f"秘密鍵が見つかりません: {fe.SERVICE_ACCOUNT_PATH}")
        return
    h = load_history()
    end = add_month(fe.TODAY_STR[:7], MONTHS_AHEAD)
    recent = add_month(fe.TODAY_STR[:7], -1)
    # すでに読んだ昔の月は飛ばす（最近の月は変わるので、いつも読み直す）
    todo = [(g, ym) for g, (_, start) in TARGETS.items() for ym in month_range(start, end)
            if ym >= recent or ym not in h["months"].get(g, {})]
    print(f"読むページ：{len(todo)} ページ（1ページ1か月分）")
    begin = time.time()
    for n, (group, ym) in enumerate(todo, 1):
        refresh(h, group, ym)
        save_history(h)
        left = (time.time() - begin) / n * (len(todo) - n) / 60
        print(f"[{n}/{len(todo)}] {group} {ym}：{len(h['months'][group][ym])} 件（残り約{left:.0f}分）")
    print("読み終わりました。Firestore に保存します。")
    creds, base_url = fe.get_firestore_client_info()
    years = {(g, ym[:4]) for g in h["months"] for ym in h["months"][g]}
    upload_years(h, creds, base_url, years)
    h["complete"] = True
    save_history(h)
    print("\n===== 集めた予定の数 =====")
    total = 0
    for g in TARGETS:
        months = {ym: rows for ym, rows in h["months"][g].items() if rows}
        count = sum(len(r) for r in months.values())
        total += count
        print(f"{g}：{count} 件（{min(months) if months else '-'} 〜 {max(months) if months else '-'}）")
    print(f"合計：{total} 件。これで完了です。")


def test():
    for group in TARGETS:
        rows = read_month(group, add_month(fe.TODAY_STR[:7], -1))
        print(f"\n=== {group} 先月：{len(rows)} 件 ===")
        for d, cat, title, num in rows[:5]:
            print(f"{d}日 [{cat}] {title} ({num})")


if __name__ == "__main__":
    try:
        test() if "--test" in sys.argv else collect_all()
    except KeyboardInterrupt:
        print("\n止めました。もう一度実行すると、続きから始めます。")
    except Exception as e:
        print(f"\n途中で止まりました：{e}\nここまでの分は残っています。もう一度実行すると、続きから始めます。")
