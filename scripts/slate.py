#!/usr/bin/env python3
"""Flow 导演场记。只处理本地文件。网页操作和影像判断由宿主 Agent 执行。"""
import argparse
import fcntl
import json
import math
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse


def check(condition, message):
    if not condition:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def duration(v):
    return type(v) in (float, int) and math.isfinite(v) and v > 0


def points(v):
    return type(v) is int and v >= 0


def load(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    check(isinstance(data, dict), f"{path.name} 顶层应为对象")
    return data


def store(path, data):
    # 在同目录先写完再发布，意外中断时不截断原账。
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     delete=False) as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def validate(film):
    for field in ("title", "story", "script", "look"):
        check(text(film.get(field)), "缺少 " + field)
    check(film.get("aspect") in ("16:9", "9:16"), "请用 16:9 或 9:16")
    check(type(film.get("fps")) is int and 1 <= film["fps"] <= 120, "fps 应为 1 到 120 的整数")
    check(film.get("limit") is None or points(film["limit"]), "limit 应为非负整数或 null")
    shots, assets = film.get("shots"), film.get("assets", [])
    check(isinstance(shots, list) and shots and isinstance(assets, list), "需要镜头数组和可选素材数组")
    entries, warnings = {}, []
    for n, item in enumerate(assets + shots):
        check(isinstance(item, dict), "镜头和素材须为对象")
        key = item.get("id")
        check(text(key) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", key) and key not in entries,
              f"编号须唯一，使用字母开头的英文数字组合 {key}")
        mode = item.get("mode")
        status = item.get("status", "planned")
        check(status in ("planned", "review", "approved", "redo"), f"{key} 状态无效")
        refs = item.get("refs", [])
        check(isinstance(refs, list) and all(text(r) and r in entries for r in refs),
              f"{key} refs 必须引用已在前面定义的素材或镜头")
        check(len(set(refs)) == len(refs), f"{key} 重复挂载同一素材")
        entries[key] = item
        if n < len(assets):
            check(mode in ("image", "local") and text(item.get("brief")), f"{key} 需 image/local 和 brief")
            if status == "approved":
                check(text(item.get("source")), f"{key} 记录已确认的项目素材名或文件")
        else:
            check(mode in ("text", "ingredients", "frames", "extend", "edit", "local"),
                  f"{key} 视频模式无效")
            for field in ("beat", "start", "end", "cut", "audio"):
                check(text(item.get(field)), f"{key} 缺少 {field}")
            sec, used = item.get("seconds"), item.get("use")
            check(duration(sec) and duration(used) and (used <= sec or mode == "extend"),
                  f"{key} 生成秒数与计划入剪秒数不符")
            check(mode not in ("ingredients", "extend", "edit") or refs, f"{key} 请指定来源 refs")
            check(mode != "frames" or 1 <= len(refs) <= 2, f"{key} 帧模式按起点、终点列出 1 至 2 项")
            check(mode != "text" or not refs, f"{key} 带引用请选择素材或帧模式")
            check(not item.get("voice") or mode == "ingredients", f"{key} 指定声音需使用素材模式")
            if status == "approved":
                check(text(item.get("file")) and text(item.get("review")), f"{key} 缺少选片文件或审看结论")
            if item.get("line"):
                check(text(item["line"]) and item["line"] in render(item), f"{key} 台词原句未出现在生成词中")
            if item.get("join"):
                prev = shots[n-len(assets)-1] if n > len(assets) else None
                check(prev and prev.get("exit") == item["join"], f"{key} join 与上镜 exit 状态标识不一致")
        if mode == "local":
            continue
        check(text(item.get("prompt")), f"{key} 缺少 prompt")
        for ref in re.findall(r"@([A-Za-z][A-Za-z0-9]*)", render(item)):
            check(ref in refs, f"{key} 未挂载 @{ref}，检查 refs")
        if re.search(r"同上|如前所述|同前一镜|上一镜的|as before|previous (shot|clip)", render(item), re.I):
            warnings.append(f"{key} 出现依赖上文的表达，改用可独立理解的状态或真实引用")
        if re.search(r"locked.off|static camera|固定机位", item["prompt"], re.I) and re.search(
                r"dolly|tracking shot|camera (pushes|pans)|镜头推进|跟拍", item["prompt"], re.I):
            warnings.append(f"{key} 复核相机是否被同时要求锁定和移动")
        if "lite" in str(item.get("model", "")).lower() and mode != "image":
            if mode in ("edit", "extend") or item.get("voice") or sec not in (4,6,8) or (mode=="ingredients" and sec!=8):
                warnings.append(f"{key} 核对 Lite 的时长、素材和编辑能力，以当前页面为准")
    if film.get("pilot"):
        check(film["pilot"] in [x["id"] for x in shots], "pilot 找不到对应镜头")
    return entries, warnings


def render(item):
    return " ".join(x.strip() for x in (item.get("prompt"), item.get("avoid"), item.get("audio")) if text(x))


def board(item, aspect):
    check(isinstance(item.get("panels", []),list), "panels 应为中间动作数组")
    panels = [item["start"], *item.get("panels", []), item["end"]]
    check(all(text(p) for p in panels), "分镜状态不能为空")
    n = len(panels)
    layout = "2 rows of 2" if n == 4 else f"one row of {n}"
    rows = " ".join(f"({i}) {frame}" for i, frame in enumerate(panels,1))
    return (f"Create one storyboard image with exactly {n} panels, {layout}, "
            f"each composed for {aspect}, in reading order. Give only the image. "
            "No printed numbers, captions, labels or extra panels. Preserve the specified "
            "identity, geography, lighting and handedness. Depict only these states. " + rows
            + " " + item.get("avoid", ""))


def book(film):
    print(f"# {film['title']}\n\n{film['story']}\n\n## 剧本\n\n{film['script']}\n")
    print(f"## 影像与声音\n\n{film['look']}\n\n{film['aspect']} · {film['fps']} fps · "
          f"计划入剪 {sum(s['use'] for s in film['shots']):g} 秒\n")
    for asset in film.get("assets", []):
        print(f"- @{asset['id']}　{asset['brief']}")
    t = 0
    for s in film["shots"]:
        end = t+s["use"]
        print(f"\n## {s['id']}　{t:g}–{end:g} 秒　{s['beat']}\n")
        print(f"{s['start']} → {s['end']}\n\n{s['cut']}\n\n{s['audio']}\n")
        print(f"拍摄 {s['mode']} · {s['seconds']:g} 秒 · 参考 {', '.join(s.get('refs', [])) or '无'}\n")
        if s.get("prompt"):
            print(" ".join(v for v in (s["prompt"], s.get("avoid")) if v))
        t = end


def ready(x, items):
    return all(items[k].get("status") == "approved" for k in dependencies(x, items))


def dependencies(x, items):
    stack, found = list(x.get("refs", [])), {}
    while stack:
        key = stack.pop()
        if key not in found:
            item = items[key]
            found[key] = [item.get("source"), item.get("file"), item.get("version")]
            stack.extend(item.get("refs", []))
    return found


def check_sources(x, items, base):
    for k in dependencies(x,items):
        src = items[k]
        if src["mode"] == "local" or src.get("file"):
            name = src.get("file") or src.get("source")
            check(text(name) and (base / name).is_file(), f"{k} 本地参考缺件")


def read_ledger(path, f):
    if not os.path.lexists(path):
        return {"project": f.get("project"), "takes": []}
    check(not path.is_symlink(), "场记账本不能是符号链接")
    log = load(path)
    check(log.get("project") and log["project"] == f.get("project"), "账本与项目不一致，请核对原项目")
    check(isinstance(log.get("takes"), list) and log["takes"], "账本为空或损坏，请核对项目记录")
    for i, rec in enumerate(log["takes"]):
        check(isinstance(rec, dict) and text(rec.get("id")) and points(rec.get("reserved"))
              and rec.get("state") in ("pending", "done", "failed", "absent"), "场记记录不完整")
        if rec["state"] == "pending":
            check(i == len(log["takes"])-1, "发现较早的未决操作，请先对账")
        else:
            check(points(rec.get("charged")) and text(rec.get("note")), "缺少结算证据或实际记账点数")
    return log


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("film", type=Path)
    sub = ap.add_subparsers(dest="action", required=True)
    for k in ("check", "book", "next", "final"):
        sub.add_parser(k)
    for k in ("prompt", "board", "hold", "settle"):
        p = sub.add_parser(k)
        p.add_argument("id")
        if k == "hold":
            p.add_argument("quote", type=int, help="页面显示的整批总价")
            p.add_argument("--balance", type=int)
            p.add_argument("--reason", help="补拍或重试依据")
        if k == "settle":
            p.add_argument("result", choices=["done", "failed", "absent"])
            p.add_argument("cost", type=int)
            p.add_argument("note", help="可复查的结果、版本、记账依据，不要填凭证")
    a = ap.parse_args()
    f = load(a.film)
    action = a.action
    base = a.film.resolve().parent
    if action != "settle":
        items, warnings = validate(f)
        for w in warnings:
            print("需复核　"+w, file=sys.stderr)
        if action == "book":
            return book(f)
        if action in ("prompt", "board", "hold"):
            x = items[a.id]
            check(x["mode"] != "local", "本地原件不提交生成")
            if action == "prompt":
                print(render(x))
                return
            if action == "board":
                check("start" in x, "board 仅用于镜头")
                print(board(x, f["aspect"]))
                return
    # 单项目单账本。同一目录内的版本共享账本。仅写入时加锁。
    if action in ("hold", "settle"):
        lock = (base/"takes.lock").open("a")
        fcntl.flock(lock, fcntl.LOCK_EX)
    path = base/"takes.json"
    log = read_ledger(path, f)
    takes = log["takes"]
    spent = sum(t.get("charged",0) for t in takes if t["state"] != "pending")
    pending = takes[-1] if takes and takes[-1]["state"] == "pending" else None
    cap = f.get("limit")
    if action == "settle":
        check(pending and pending["id"] == a.id, "没有此镜的待核记录")
        check(points(a.cost) and text(a.note), "需要点数和结算依据")
        check(a.result != "absent" or a.cost == 0, "确认未提交的操作应为 0 点")
        pending.update(state=a.result, charged=a.cost, note=a.note)
        store(path, log)
        print(f"本项目已记 {spent+a.cost} 点。结算不等于审片。")
        if a.cost > pending["reserved"] or (points(cap) and spent+a.cost > cap):
            print("警告　实扣超过报价或预算，已照实入账，请先核对再继续", file=sys.stderr)
        return
    if points(cap) and spent > cap:
        warnings.append("累计已记点数超过本片上限，暂停生成并核对")
    report = dict(title=f["title"], shots=len(f["shots"]), seconds=sum(s["use"] for s in f["shots"]),
                  spent=spent, limit=cap, pending=pending, warnings=warnings)
    if action == "check":
        print(json.dumps(report, ensure_ascii=False))
        return
    check(not pending, f"存在待核任务 {pending and pending['id']}。请查原项目和点数活动，禁止重复提交")
    if action == "final":
        check(cap is None or spent <= cap, "实际支出超上限，请先披露并核对")
        total = 0
        for s in f["shots"]:
            check(s.get("status") == "approved" and ready(s, items)
                  and not Path(s["file"]).is_absolute() and (base/s["file"]).is_file(),
                  f"{s['id']} 镜头、引用或原片待核")
            check_sources(s,items,base)
            start, end = s.get("in"), s.get("out")
            check((duration(start) or (type(start) in (float,int) and start == 0))
                  and duration(end) and start < end and abs(end-start-s["use"]) <= 1/f["fps"],
                  f"{s['id']} 请填写实际 in/out，且与计划入剪时长 use 相符")
            total += end-start
            last = next((t for t in reversed(takes) if t["id"] == s["id"] and t["state"] == "done"), None)
            if last and "sources" in last and last["sources"] != dependencies(s,items):
                check(text(s.get("recheck")), f"{s['id']} 引用版本已改变，请重审并填写 recheck")
        check(abs(total-report["seconds"]) <= 1/f["fps"], "总剪辑时长与计划偏差超过一帧")
        print("已核清单和素材路径，仍需剪辑解码与实际视听复核")
        return
    if action == "next":
        pool = [i for i in items.values() if i.get("status") != "approved" and ready(i, items)]
        pool.sort(key=lambda i: i["id"] != f.get("pilot"))
        check(pool or all(x.get("status")=="approved" for x in items.values()), "缺少可工作的镜头")
        if not pool:
            print("全部标为已审，执行 final 后剪辑")
            return
        x = pool[0]
        prior = next((t for t in reversed(takes) if t["id"] == x["id"]), None)
        print(json.dumps(dict(item=x, last=prior, spent=spent, limit=cap), ensure_ascii=False))
        return
    url = urlparse(f.get("project") or "")
    check(url.scheme == "https" and url.hostname in ("flow.google.com","labs.google") and
          "/project/" in url.path and url.path.split("/project/")[-1].strip("/") and not
          (url.query or url.fragment or url.username or url.password), "请记录实际项目主网址，去掉查询参数与片段")
    check(ready(x,items) and x.get("status","planned") in ("planned","redo"), "引用未通过或镜头已交审")
    check_sources(x,items,base)
    check(points(cap) and points(a.quote) and spent+a.quote <= cap, "缺少项目限额、报价无效或超额")
    check((a.balance is not None and a.balance >= a.quote) or (a.balance is None and not a.quote),
          "请核实当前余额，余额需覆盖本次总价")
    check(not any(t["id"] == a.id for t in takes) or text(a.reason), "重复镜头请记录重试依据和变化")
    check(text(x.get("model")) and text(x.get("size")) and type(x.get("count")) is int and x["count"]>0,
          "提交前请回填页面上的 model、size、count")
    rec = dict(id=a.id, at=datetime.now(timezone.utc).isoformat(), state="pending", reserved=a.quote,
               balance=a.balance, aspect=f["aspect"], item=x, sources=dependencies(x,items), reason=a.reason)
    takes.append(rec)
    store(path, log)
    print(f"已为 {a.id} 预记 {a.quote} 点，尚余预算 {cap-spent-a.quote} 点。没有操作网页。")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, TypeError, OverflowError) as exc:
        sys.exit(f"场记检查未通过　{exc}")
