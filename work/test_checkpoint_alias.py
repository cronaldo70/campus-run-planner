"""Regression: checkpoint recognition, OCR cleaning, blue-dot anchor and indoor real start.

Verifies every real screenshot in work/ with full production Site geometry
(inside / road / blocked) so indoor dormitory fixes are never killed by building
penalties, wrapped/noisy map labels still anchor to the blue dot, and a mis-located
checkpoint (like 篮球场南门 in shot-144638.png) is caught cleanly.
"""

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "outputs" / "real-run-planner"
sys.path.insert(0, str(HERE))

import real_position  # noqa: E402
import read_checkpoints  # noqa: E402
import real_run_sim as bridge  # noqa: E402
from checkpoint_reader import APP_ALIASES, match, parse  # noqa: E402

failures = []


def check(name, condition, detail=""):
    if condition:
        print(f"  OK   {name} {detail}")
    else:
        failures.append(name)
        print(f"  FAIL {name} {detail}")


data = json.loads((HERE / "campus.json").read_text(encoding="utf-8"))
site = bridge.Site(data)
labels = {name: tuple(point) for name, point in data["labels"]}

print("1. 名字清洗、数字保留、图标剥离与别名")
rows = parse([
    (0, 210, "0 体 育 馆 大 门 （ 距 你 317 米 ）"),
    (0, 220, "O 文 典 阁 西 门 （ 距 你 378 米 ）"),
    (0, 230, "0 蕙 园 3 栋 （ 距 你 250 米 ）"),
    (0, 240, "Q 人 文 楼 东 侧 （ 距 你 510 米"),
])
names = [name for name, _ in rows]
check("parse cleans brackets, icons & preserves digits",
      names == ["体育馆大门", "文典阁西门", "蕙园3栋", "人文楼东侧"], str(rows))
check("alias table has 体育馆大门", APP_ALIASES["体育馆大门"] == "主体育场南门")
pairs = match(names, labels)
check("体育馆大门 → 主体育场南门", pairs.get("体育馆大门") == "主体育场南门", str(pairs))
check("文典阁西门 keeps its gate", pairs.get("文典阁西门") == "文典阁西门")
check("蕙园3栋 keeps its number", pairs.get("蕙园3栋") == "蕙园3栋")

print("2. 扩充词表与容错匹配（resolve）")
should_resolve = [
    ("体育馆大门", "主体育场南门"),
    ("体育馆东门", "主体育场东门"),
    ("图书馆西门", "文典阁西门"),
    ("安徽大学磬苑校区文典阁西门", "文典阁西门"),
    ("文典阁(西门)", "文典阁西门"),
    ("榴园食堂", "榴园餐厅"),
    ("榴园食堂东侧", "榴园餐厅东侧"),
    ("橘园餐厅", "桔园餐厅"),
    ("蕙园三栋", "蕙园3栋"),
    ("蕙园5号楼", "蕙园5栋"),
    ("社科A楼", "社科A楼"),
    ("社科B楼东侧", "社科B楼东侧"),
    ("适之楼", "适之楼"),
    ("大学生活动中心", "大学生活动中心"),
    ("鸣磬广场", "鸣磬广场"),
    ("杏坛广场", "杏坛广场"),
    ("东门", "东门"),
    ("北门", "北门"),
    ("梧桐园", "梧桐园"),
    ("鹅池", "鹅池"),
    ("名人景观墙碑记", "名人景观墙碑记"),
    ("计算机科学与技术学院", "计算机科学与技术学院"),
    ("法学院", "法学院"),
    ("南体育场", "南体育场"),
    ("北篮球场", "北篮球场"),
    ("磐苑广场", "磬苑广场"),
    ("人文棧东侧", "人文楼东侧"),
    ("文典间西门", "文典阁西门"),
    ("O文典阁西门", "文典阁西门"),
    ("0体育馆大门", "主体育场南门"),
]
for raw, expected in should_resolve:
    got_name, got_pt = read_checkpoints.resolve_with_name(labels, raw)
    check(f"resolve({raw}) -> {expected}", got_name == expected and got_pt is not None, f"got={got_name}")

should_miss = ["不存在的楼", "不存在的东西", "蕙园11栋", "理工Z楼", "火星基地"]
for raw in should_miss:
    got_name, got_pt = read_checkpoints.resolve_with_name(labels, raw)
    check(f"reject unknown {raw}", got_pt is None, f"got={got_name}")

print("3. 起点反解（所有真机截图，带真实 Site 建筑/水域/道路约束）")
dorm_ref = labels["榴园"]

shot1 = ROOT / "work" / "now-214420.png"
if shot1.is_file():
    raw_bytes = shot1.read_bytes()
    anchor = real_position.map_anchor(labels, raw_bytes)
    check("now-214420 蓝点旁标签是榴园", anchor is not None and anchor[1] == "榴园",
          "" if anchor is None else f"{anchor[1]} ({anchor[2]:.0f}px)")
    fix = real_position.read_and_resolve(
        labels, labels,
        inside=site.inside, road=site.road, blocked=site.blocked,
        screen=raw_bytes,
    )
    near = math.dist(fix.point, dorm_ref)
    check("now-214420 室内真实起点落在榴园附近（含 Site 约束）", near <= 60.0,
          f"pt={tuple(round(v,1) for v in fix.point)} dist={near:.1f}m note={fix.note}")
    resolved = read_checkpoints.read_checkpoints(labels, screen=raw_bytes)
    check("now-214420 GUI 读到两个打卡点", len(resolved) == 2 and all(p is not None for _, p in resolved),
          str([(n, p is not None) for n, p in resolved]))

shot2 = ROOT / "work" / "phone_now.png"
if shot2.is_file():
    raw_bytes = shot2.read_bytes()
    fix = real_position.read_and_resolve(
        labels, labels,
        inside=site.inside, road=site.road, blocked=site.blocked,
        screen=raw_bytes,
    )
    near = math.dist(fix.point, dorm_ref)
    check("phone_now 室内真实起点落在榴园附近（含 Site 约束）", near <= 60.0,
          f"pt={tuple(round(v,1) for v in fix.point)} dist={near:.1f}m note={fix.note}")
    resolved = read_checkpoints.read_checkpoints(labels, screen=raw_bytes)
    check("phone_now 读到文典阁西门与人文楼东侧",
          [n for n, _ in resolved] == ["文典阁西门", "人文楼东侧"] and all(p is not None for _, p in resolved),
          str([n for n, _ in resolved]))

shot3 = ROOT / "work" / "shot-144638.png"
if shot3.is_file():
    raw_bytes = shot3.read_bytes()
    anchor = real_position.map_anchor(labels, raw_bytes)
    check("shot-144638 蓝点旁标签是榴园或后勤服务中心（不再跳过带0行）",
          anchor is not None and anchor[1] in ("榴园", "后勤服务中心"),
          "" if anchor is None else f"{anchor[1]} ({anchor[2]:.0f}px)")
    fix = real_position.read_and_resolve(
        labels, labels,
        inside=site.inside, road=site.road, blocked=site.blocked,
        screen=raw_bytes,
    )
    near = math.dist(fix.point, dorm_ref)
    check("shot-144638 异常打卡点兜底后起点仍落在榴园附近", near <= 80.0,
          f"pt={tuple(round(v,1) for v in fix.point)} dist={near:.1f}m note={fix.note}")

shot4 = ROOT / "work" / "shot-state.png"
if shot4.is_file():
    raw_bytes = shot4.read_bytes()
    try:
        real_position.read_and_resolve(
            labels, labels,
            inside=site.inside, road=site.road, blocked=site.blocked,
            screen=raw_bytes,
        )
        check("shot-state 4公里旧模拟位置应提示恢复", False, "未报错")
    except ValueError as err:
        check("shot-state 4公里旧模拟位置正确报错提示", "公里" in str(err), str(err))

shot5 = ROOT / "work" / "shot-live.png"
if shot5.is_file():
    raw_bytes = shot5.read_bytes()
    resolved = read_checkpoints.read_checkpoints(labels, screen=raw_bytes)
    check("shot-live 跑步中也能读出全部2个打卡点（含已打卡行）",
          len(resolved) == 2 and all(p is not None for _, p in resolved),
          str([(n, p is not None) for n, p in resolved]))

print("4. 近距离打卡点（< 20 m）不再被丢弃")
close_truth = labels["文典阁西门"]
close_pairs = [
    ("文典阁西门", 8.0),
    ("笃行北楼", math.dist(close_truth, labels["笃行北楼"])),
]
close_fix = real_position.resolve(
    close_pairs, labels,
    inside=site.inside, road=site.road, blocked=site.blocked,
    anchor=(labels["文典阁"], "文典阁", 60.0),
)
check("距打卡点 8 米时正常参与反解", math.dist(close_fix.point, close_truth) <= 20.0,
      f"dist={math.dist(close_fix.point, close_truth):.1f}m")

print()
if failures:
    print(f"failures: {len(failures)} -> {failures}")
    raise SystemExit(1)
print("failures: 0")
