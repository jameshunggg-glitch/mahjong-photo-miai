#!/usr/bin/env python3
"""Turn a table read from a photo into a Miai position: an editor link, and Miai's advice.

    python tools/miai_position.py examples/tweet-2026-12-24.json          # link + advice
    python tools/miai_position.py table.json --no-ask                     # link only
    python tools/miai_position.py table.json --json                       # also print the MJAI events

The table file format is described in docs/table-format.md.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
import zlib
from collections import Counter

SITE = "https://riichi.miai.moe"
REL = {"me": 0, "shimocha": 1, "toimen": 2, "kamicha": 3}  # steps after me in turn order
REL_ZH = {"me": "自己", "shimocha": "下家", "toimen": "對面", "kamicha": "上家"}
TILES = {f"{n}{s}" for s in "mps" for n in range(1, 10)} | {"5mr", "5pr", "5sr"} | set("ESWNPFC")
ZH = {"E": "東", "S": "南", "W": "西", "N": "北", "P": "白", "F": "發", "C": "中"}


class TableError(ValueError):
    pass


def zh(tile: str) -> str:
    if tile in ZH:
        return ZH[tile]
    red = tile.endswith("r")
    n, s = tile[0], tile[1]
    return ("赤" if red else "") + n + {"m": "萬", "p": "筒", "s": "索"}[s]


def plain(tile: str) -> str:
    """5mr -> 5m, for counting copies."""
    return tile[:2] if tile.endswith("r") else tile


def check_tile(tile: str, where: str) -> str:
    if tile not in TILES:
        raise TableError(f"{where}: unknown tile {tile!r}")
    return tile


def parse_discard(text: str, where: str) -> dict:
    """'6s' / '6s!' (riichi) / 'P@toimen' (called away by toimen) / '5s*' (tsumogiri)."""
    d = {"riichi": False, "called_by": None, "tsumogiri": False}
    if "@" in text:
        text, who = text.split("@", 1)
        if who not in REL or who == "":
            raise TableError(f"{where}: unknown caller {who!r}")
        d["called_by"] = who
    while text and text[-1] in "!*":
        d["riichi" if text[-1] == "!" else "tsumogiri"] = True
        text = text[:-1]
    d["pai"] = check_tile(text, where)
    return d


def load(table: dict) -> dict:
    """Read and check the table, and resolve relative seats to Miai's absolute seats."""
    rnd = table["round"]
    kyoku = int(rnd["kyoku"])
    if not 1 <= kyoku <= 4:
        raise TableError("round.kyoku must be 1-4")
    dealer_rel = table["dealer"]
    dealer_abs = kyoku - 1
    me_abs = (dealer_abs - REL[dealer_rel]) % 4
    seat_of = {rel: (me_abs + step) % 4 for rel, step in REL.items()}

    rivers = {rel: [parse_discard(t, f"rivers.{rel}[{i}]") for i, t in enumerate(table["rivers"].get(rel, []))]
              for rel in REL}
    melds = {rel: list(table.get("melds", {}).get(rel, [])) for rel in REL}
    for rel, ms in melds.items():
        for m in ms:
            if m["type"] not in ("chi", "pon", "daiminkan"):
                raise TableError(f"melds.{rel}: only chi/pon/daiminkan are supported, fix kans in the editor")
            check_tile(m["pai"], f"melds.{rel}")
            for t in m["consumed"]:
                check_tile(t, f"melds.{rel}")
    hand = [check_tile(t, "hand") for t in table["hand"]]
    drawn = check_tile(table["drawn"], "drawn")
    doras = [check_tile(t, "dora_markers") for t in table["dora_markers"]]
    if len(doras) != 1:
        raise TableError("exactly one dora marker is supported (no kans)")
    my_calls = sum(1 for d in sum(rivers.values(), []) if d["called_by"] == "me")
    if len(hand) != 13 - 3 * my_calls:
        raise TableError(f"hand has {len(hand)} tiles; with {my_calls} call(s) it should have {13 - 3 * my_calls}")
    scores = [0] * 4
    for rel, s in table["scores"].items():
        scores[seat_of[rel]] = int(s)
    return dict(
        bakaze=rnd["bakaze"], kyoku=kyoku, honba=int(rnd.get("honba", 0)), kyotaku=int(rnd.get("kyotaku", 0)),
        dealer_abs=dealer_abs, me_abs=me_abs, seat_of=seat_of, rel_of={v: k for k, v in seat_of.items()},
        rivers=rivers, melds=melds, hand=hand, drawn=drawn, dora=doras[0], scores=scores,
        turn=int(table["turn"]), mode=table.get("mode", "balanced"), east=bool(table.get("east_only", False)),
    )


def visible_counts(t: dict) -> Counter:
    c = Counter(plain(x) for x in t["hand"] + [t["drawn"], t["dora"]])
    for rel in REL:
        for d in t["rivers"][rel]:
            c[plain(d["pai"])] += 1
        for m in t["melds"][rel]:
            c.update(plain(x) for x in m["consumed"])
    return c


def simulate(t: dict) -> tuple[list[dict], list[str]]:
    """Play the rivers out in turn order up to my `turn`-th draw. Returns (public events, warnings).

    Events here leave my own draws as '?'; build_streams fills them in for the action API.
    """
    warnings = []
    seat_of, rel_of = t["seat_of"], t["rel_of"]
    idx = {rel: 0 for rel in REL}
    meld_idx = {rel: 0 for rel in REL}
    scores = list(t["scores"])
    events: list[dict] = []
    seat = t["dealer_abs"]
    after_call = False
    while True:
        rel = rel_of[seat]
        if not after_call:
            if rel == "me":
                # Stop at my draw once my river holds turn - 1 discards (calls make this differ from my draw count).
                if idx["me"] == t["turn"] - 1:
                    events.append({"type": "tsumo", "actor": seat, "pai": t["drawn"], "_final": True})
                    break
            events.append({"type": "tsumo", "actor": seat, "pai": "?"})
        river = t["rivers"][rel]
        if idx[rel] >= len(river):
            who = REL_ZH[rel]
            raise TableError(f"{who} 的河在第 {idx[rel] + 1} 張就用完了，但還沒輪到我第 {t['turn']} 巡："
                             "可能有牌沒讀到、副露沒標，或巡目寫錯")
        d = river[idx[rel]]
        idx[rel] += 1
        if d["riichi"]:
            events.append({"type": "reach", "actor": seat})
        events.append({"type": "dahai", "actor": seat, "pai": d["pai"], "tsumogiri": d["tsumogiri"]})
        after_call = False
        if d["called_by"]:
            caller = d["called_by"]
            ms = t["melds"][caller]
            if meld_idx[caller] >= len(ms):
                raise TableError(f"{REL_ZH[rel]} 的 {d['pai']} 被{REL_ZH[caller]}叫走，但 melds.{caller} 裡沒有對應的副露")
            m = ms[meld_idx[caller]]
            meld_idx[caller] += 1
            if plain(m["pai"]) != plain(d["pai"]):
                raise TableError(f"melds.{caller}[{meld_idx[caller] - 1}] 的 pai {m['pai']} 跟河裡被叫的 {d['pai']} 不符")
        if d["riichi"]:  # the hand went on, so nobody won on the riichi discard
            scores[seat] -= 1000
            events.append({"type": "reach_accepted", "actor": seat, "deltas": [-1000 if s == seat else 0 for s in range(4)],
                           "scores": list(scores)})
        if d["called_by"]:
            caller_abs = seat_of[d["called_by"]]
            ev = {"type": m["type"], "actor": caller_abs, "target": seat, "pai": d["pai"], "consumed": list(m["consumed"])}
            events.append(ev)
            if m["type"] == "daiminkan":
                raise TableError("大明槓請先當成碰，再到編輯頁修正")
            seat = caller_abs
            after_call = True
            continue
        seat = (seat + 1) % 4
    for rel in REL:
        rest = len(t["rivers"][rel]) - idx[rel]
        if rest:
            warnings.append(f"{REL_ZH[rel]}的河之後還有 {rest} 張（倒回第 {t['turn']} 巡後未使用）")
    return events, warnings


def my_history(t: dict, public: list[dict]) -> tuple[list[str], dict[int, str]]:
    """A deal and draws for me that end in the hand I hold now, discarding every tile from the hand (手切).

    Walks my own events backwards from the hand now. Returns (deal, {event index: drawn tile}).
    """
    me = t["me_abs"]
    hand = Counter(t["hand"])  # concealed tiles before the final draw
    draws: dict[int, str] = {}
    mine = [i for i, e in enumerate(public) if e.get("actor") == me and e["type"] != "reach_accepted"]
    # Find whether I am in riichi at each discard (forward pass).
    riichi_at = set()
    on = False
    for i in mine:
        e = public[i]
        if e["type"] == "dahai" and on:
            riichi_at.add(i)
        if e["type"] == "reach":
            on = True
    for i in reversed(mine):
        e = public[i]
        if e.get("_final"):
            continue
        if e["type"] == "dahai":
            hand[e["pai"]] += 1
            next_discard = e["pai"]
            forced = i in riichi_at
        elif e["type"] in ("chi", "pon", "daiminkan"):
            for x in e["consumed"]:
                hand[x] += 1
        elif e["type"] == "tsumo":
            if forced:
                x = next_discard
            else:
                options = [x for x in hand if hand[x] > 0 and x != next_discard] or [next_discard]
                x = sorted(options)[0]
            hand[x] -= 1
            draws[i] = x
    deal = list(hand.elements())
    if len(deal) != 13:
        raise TableError(f"reconstructed deal has {len(deal)} tiles")
    return sorted(deal), draws


def build_streams(t: dict, public: list[dict]) -> tuple[list[dict], list[dict]]:
    """(editor events, action API events) from the public play."""
    me = t["me_abs"]
    start_kyoku = {"type": "start_kyoku", "bakaze": t["bakaze"], "kyoku": t["kyoku"], "honba": t["honba"],
                   "kyotaku": t["kyotaku"], "oya": t["dealer_abs"], "scores": list(t["scores"]),
                   "dora_marker": t["dora"]}
    deal, draws = my_history(t, public)
    final_hand = t["hand"] + [t["drawn"]]

    editor = [{"type": "start_game", "names": ["A", "B", "C", "D"]},
              dict(start_kyoku, tehais=[["?"] * 13 for _ in range(4)])]
    action = [{"type": "start_game", "id": me, "aka_flag": True, "num_players": 4},
              dict(start_kyoku, tehais=[deal if s == me else ["?"] * 13 for s in range(4)])]
    for i, e in enumerate(public):
        ev = {k: v for k, v in e.items() if not k.startswith("_")}
        editor.append(dict(ev))
        if e["type"] == "tsumo" and e["actor"] == me and not e.get("_final"):
            ev = dict(ev, pai=draws[i])
        if e["type"] == "dahai" and e["actor"] == me:
            # 摸切 only where the made-up draw just before is this very tile (forced after my riichi).
            j = i - 1 if public[i - 1]["type"] != "reach" else i - 2
            ev["tsumogiri"] = public[j]["type"] == "tsumo" and draws.get(j) == e["pai"]
        action.append(ev)
    editor[-1].update({"tehai_seat": me, "tehai": final_hand, "tehai_drawn": t["drawn"]})
    return editor, action


def editor_link(t: dict, events: list[dict]) -> str:
    position = {"seat": t["me_abs"], "east": t["east"], "mode": t["mode"], "source": None, "events": events}
    raw = json.dumps(position, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    data = c.compress(raw) + c.flush()
    return SITE + "/e#d=" + base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def miai_check(events: list[dict], seat: int) -> str:
    """Run Miai's own editor check if a viewer checkout is available (tools/setup.sh)."""
    viewer = os.environ.get("MIAI_VIEWER", os.path.expanduser("~/.cache/miai-riichi-viewer"))
    if not os.path.isdir(viewer):
        return "skipped (run tools/setup.sh to enable)"
    sys.path.insert(0, viewer)
    try:
        from miai.riichi.edit_requests import checked_stream
    except Exception as e:  # missing riichienv etc.
        return f"skipped ({type(e).__name__}: {e})"
    checked_stream(events, seat)
    return "ok"


def post(path: str, body: dict) -> dict:
    req = urllib.request.Request(SITE + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", "user-agent": "mahjong-photo-miai"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3:
                time.sleep(float(e.headers.get("Retry-After", "2")) + 0.5)
                continue
            raise RuntimeError(f"{path}: HTTP {e.code} {e.read().decode(errors='replace')[:500]}")
    raise RuntimeError("unreachable")


def ask(t: dict, events: list[dict]) -> dict:
    player = post("/api/act/players", {})["player"]
    time.sleep(0.2)
    answer = post("/api/act/options", {"queries": [{"player": player, "input": {
        "events": events, "mode": t["mode"], "east": t["east"]}}]})["answers"][0]
    if answer.get("error"):
        raise RuntimeError(f"Miai: {answer['error']}")
    return answer["action"]


def describe(action: dict) -> str:
    k = action["type"]
    if k == "dahai":
        return f"打 {zh(action['pai'])}" + ("（摸切）" if action.get("tsumogiri") else "")
    if k == "reach":
        return "立直"
    if k == "hora":
        return "和了（自摸）"
    if k in ("ankan", "kakan"):
        return f"{'暗槓' if k == 'ankan' else '加槓'} {zh(action.get('pai') or action['consumed'][0])}"
    if k == "ryukyoku":
        return "九種九牌流局"
    return json.dumps(action, ensure_ascii=False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("table")
    ap.add_argument("--no-ask", action="store_true", help="only build the link")
    ap.add_argument("--json", action="store_true", help="print the events too")
    args = ap.parse_args()
    with open(args.table, encoding="utf-8") as f:
        t = load(json.load(f))

    over = {k: v for k, v in visible_counts(t).items() if v > 4}
    if over:
        print("⚠ 有牌超過 4 張，必有讀錯：" + "、".join(f"{zh(k)}×{v}" for k, v in over.items()))
    public, warnings = simulate(t)
    editor, action = build_streams(t, public)
    for w in warnings:
        print("· " + w)
    print("Miai check:", miai_check(editor, t["me_abs"]))
    print("\n編輯頁連結：\n" + editor_link(t, editor))
    if args.json:
        print(json.dumps({"editor": editor, "action": action}, ensure_ascii=False, indent=1))
    if args.no_ask:
        return 0
    act = ask(t, action)
    meta = act.get("meta", {})
    print("\nMiai 建議：" + describe(act))
    for o in meta.get("options", [])[:5]:
        print(f"  {o['p'] * 100:5.1f}%  {describe(o['action'])}")
    if meta.get("riichi_discards"):
        print("  立直時打：")
        for o in meta["riichi_discards"][:5]:
            print(f"  {o['p'] * 100:5.1f}%  {describe(o['action'])}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except TableError as e:
        print("讀入錯誤：", e, file=sys.stderr)
        sys.exit(2)
