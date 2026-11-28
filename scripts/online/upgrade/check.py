"""Prepare a returning family's browser on the previous release, then verify its automatic upgrade."""
import argparse
import hashlib
import json
import re
import shutil
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError, sync_playwright

HERE = Path(__file__).resolve().parent
FIXTURE = HERE.parents[1] / "tests/fixtures/release-upgrade.json"
CHROME = dict(channel="chrome", viewport={"width": 1000, "height": 800}, locale="zh-CN", timezone_id="Asia/Shanghai")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def artifact_entry(directory, release):
    require(read(directory / "release.json") == release, f"发布包版本与准备记录不符：{directory}")
    html = (directory / "index.html").read_text(encoding="utf-8")
    match = re.search(r'<script\b[^>]*\bsrc="(/assets/main-[^"]+\.js)"', html)
    require(match, f"找不到网页入口脚本：{directory}")
    return match[1]


def live_release(request, origin):
    response = request.get(f"{origin}/release.json?upgrade-test={time.time_ns()}", timeout=10000)
    try:
        require(response.ok, f"读取线上版本失败，HTTP {response.status}")
        return response.json()
    finally:
        response.dispose()


def wait_for_candidate(request, baseline):
    # Do not reconnect the old tab while the public alias still serves the old release.
    deadline = time.monotonic() + 120
    last = None
    while time.monotonic() < deadline:
        try:
            last = live_release(request, baseline["origin"])
        except (BrowserError, ValueError, RuntimeError) as error:
            last = str(error)
        if last == baseline["candidate"]:
            return
        if isinstance(last, dict) and last != baseline["previous"]:
            raise RuntimeError(f"正式站点已切换到另一版本：{last}")
        time.sleep(2)
    raise RuntimeError(f"正式站点尚未确认本次发布，最近一次查询结果：{last}")


def open_parent(page):
    page.locator(".path-tools .parent-btn").press("Enter")
    question = page.locator(".gate-q").inner_text()
    operands = re.match(r"\s*(\d+)\s*\+\s*(\d+)", question)
    require(operands, f"无法识别家长验证题目：{question}")
    keypad = page.locator(".keypad")
    for digit in str(int(operands[1]) + int(operands[2])):
        keypad.get_by_role("button", name=digit, exact=True).click()
    keypad.get_by_role("button", name="确定").click()
    page.locator(".parent-path-summary").wait_for()


def progress(page):
    # Read the durable save, independently of the React state displayed in the report.
    saved = page.evaluate("""async () => {
      const db = await new Promise((resolve, reject) => {
        const request = indexedDB.open('pokepal');
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
      try {
        return await new Promise((resolve, reject) => {
          const row = db.transaction('kv').objectStore('kv').get('save');
          row.onsuccess = () => resolve(row.result?.value);
          row.onerror = () => reject(row.error);
        });
      } finally { db.close(); }
    }""")
    label = page.locator(".parent-path-summary .pchart-badge-pill").inner_text()
    counts = re.search(r"(\d+)\s*/\s*\d+", label)
    require(counts, f"家长页缺少路线星数：{label}")
    keys = ("learning", "captures", "dex", "path", "wordStats", "participation", "trainer", "balls", "energy")
    return {**{key: saved.get(key) for key in keys}, "stars": int(counts[1])}


def prepare(engine, directory, receipt_path):
    receipt = read(receipt_path)
    origin = receipt["origin"]
    compatibility = receipt["compatibility"]
    previous, candidate = compatibility["production"], receipt["candidate"]
    require(previous["id"] != candidate["id"], "线上已经是此版本，请用原发布验收目录重跑 verify。")
    baseline = dict(origin=origin, previous=previous, candidate=candidate,
                    previousEntry=artifact_entry(Path(compatibility["source"]), previous),
                    candidateEntry=artifact_entry(Path("dist-online"), candidate))
    profile = directory / "previous-profile"
    profile.mkdir()  # Starting a baseline always requires a fresh profile.
    with engine.chromium.launch_persistent_context(profile, **CHROME) as context:
        page = context.pages[0]
        page.goto(origin, wait_until="domcontentloaded")
        page.locator(f'script[src="{baseline["previousEntry"]}"]').wait_for(state="attached")
        for label in ("先看须知", "我是家长，已了解，一起开始", "交给孩子"):
            page.get_by_role("button", name=label, exact=True).click()
        page.locator(".avatar-choice").first.click()
        open_parent(page)
        page.get_by_role("button", name="应用维护").click()
        page.locator('.parent-fold input[type=file][accept="application/json"]').set_input_files(FIXTURE)
        open_parent(page)
        saved = progress(page)
        fixture = read(FIXTURE)
        completed = {key for key, unit in saved["learning"]["units"].items() if unit.get("completedAt")}
        require(completed == set(fixture["learning"]["units"]) and
                set(saved["learning"]["records"]) == set(fixture["learning"]["records"]) and
                [c["id"] for c in saved["captures"]] == [c["id"] for c in fixture["captures"]] and
                saved["stars"] > 0, "上一版未能载入测试存档的课程、词条、伙伴或星星。")
        baseline["progress"] = saved
        page.screenshot(path=directory / "before.png")
        deadline = time.monotonic() + 60
        while not page.evaluate("() => !!navigator.serviceWorker.controller"):
            require(time.monotonic() < deadline, "上一版未能安装网页缓存。")
            page.wait_for_timeout(150)
        live = page.evaluate("""async () => {
          const response = await fetch('/release.json?baseline=' + Date.now(), {
            cache: 'no-store', signal: AbortSignal.timeout(15000)
          });
          if (!response.ok) throw Error('读取上一版发布信息失败');
          return response.json();
        }""")
        require(live == previous, "建立基线时正式站点已经换版。")
        open_cached_previous(context, page, baseline)
    write(directory / "baseline.json", baseline)
    print(f"上一版基线已就绪：{previous['id']}，{len(completed)} 课、{len(saved['captures'])} 位伙伴、{saved['stars']} 颗星。")


def play_minigame(page, responses):
    page.get_by_role("button", name="返回", exact=True).click()
    page.locator(".path-extra").get_by_role("button", name="小游戏").click()
    page.locator(".practice-option").filter(has_text="听一听").click()
    page.locator(".task-listen .practice-card").wait_for()
    dismiss = page.locator(".task-listen .guide-dismiss")
    if dismiss.is_visible():
        dismiss.click()
    page.locator(".task-listen .round-hear, .task-listen .replay").first.click()

    # Match an actual completed English utterance to its byte range in a real fetched recording pack.
    recordings = {}
    indexes, packs = {}, {}
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        while responses:
            response = responses.pop(0)
            path = urlsplit(response.url).path
            if path.startswith("/voice-online/index/"):
                indexes.update(response.json())
            elif path.startswith("/voice-online/packs/"):
                packs[Path(path).name] = response.body()
        for key, entry in list(indexes.items()):
            pack, offset, length = entry[:3]
            if pack in packs:
                if key.startswith(("en|", "en~slow|")):
                    data = packs[pack][offset:offset + length]
                    if len(data) == length:
                        recordings[hashlib.sha256(data).hexdigest()] = key
                del indexes[key]
        for event in page.evaluate("() => window.__releaseVoiceEvents"):
            if event["digest"] in recordings:
                return {**event, "line": recordings[event["digest"]]}
        page.wait_for_timeout(150)
    raise RuntimeError("点播后没有完整播出与线上配音包匹配的英文录音。")


def open_cached_previous(context, page, baseline):
    context.set_offline(True)
    page.goto(baseline["origin"], wait_until="domcontentloaded")
    page.locator(".start-go").wait_for()
    page.locator(f'script[src="{baseline["previousEntry"]}"]').wait_for(state="attached")
    require(page.evaluate("() => !!navigator.serviceWorker.controller"), "断网重开时旧版缓存未接管页面。")


def verify_attempt(engine, directory, attempt, baseline, navigations, errors):
    api = engine.request.new_context()
    try:
        wait_for_candidate(api, baseline)
    finally:
        api.dispose()
    # Chrome consumes the old cache during the upgrade. Keep the baseline intact for a repeat run.
    with tempfile.TemporaryDirectory() as temp:
        profile = shutil.copytree(directory / "previous-profile", Path(temp) / "profile")
        with engine.chromium.launch_persistent_context(profile, **CHROME) as context:
            context.add_init_script(path=HERE / "observe-voice.browser.js")
            page = context.pages[0]
            responses = []
            page.on("framenavigated", lambda frame: navigations.append(frame.url) if frame == page.main_frame else None)
            page.on("response", lambda r: responses.append(r) if r.ok and "/voice-online/" in r.url else None)
            page.on("pageerror", lambda error: errors.append(str(error)))
            open_cached_previous(context, page, baseline)
            context.set_offline(False)
            page.locator(f'script[src="{baseline["candidateEntry"]}"]').wait_for(state="attached", timeout=90000)
            page.locator(".start-go").wait_for()
            tried = page.evaluate("() => sessionStorage.getItem('pokepal-auto-update')")
            require(tried == baseline["candidate"]["id"] and
                    any(urlsplit(url).path in ("/release-entry", "/release-entry.html") for url in navigations),
                    "页面未通过自动更新入口打开本次发布。")
            page.locator(".start-go").press("Enter")
            open_parent(page)
            saved = progress(page)
            write(attempt / "after.json", saved)
            page.screenshot(path=attempt / "after.png")
            differences = [key for key, value in baseline["progress"].items() if saved.get(key) != value]
            require(not differences, f"升级前后存档不一致：{', '.join(differences)}")
            voice = play_minigame(page, responses)
            require(not errors, f"页面脚本报错：{errors}")
            page.screenshot(path=attempt / "minigame.png")
    write(attempt / "passed.json", dict(previous=baseline["previous"], candidate=baseline["candidate"],
                                        courses=sum(bool(unit.get("completedAt")) for unit in saved["learning"]["units"].values()),
                                        records=len(saved["learning"]["records"]), stars=saved["stars"],
                                        partners=[c["id"] for c in saved["captures"]], voice=voice,
                                        navigation=navigations))
    print(f"自动更新与旧存档核对通过，小游戏播放了 {voice['line']}。")


def verify(engine, directory):
    baseline = read(directory / "baseline.json")
    attempt = Path(tempfile.mkdtemp(prefix="verify-", dir=directory))
    print(f"本次验收结果：{attempt}", flush=True)
    navigations, errors = [], []
    try:
        verify_attempt(engine, directory, attempt, baseline, navigations, errors)
    except Exception as error:
        write(attempt / "failure.json", dict(error=str(error), navigation=navigations, pageErrors=errors))
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seed = commands.add_parser("prepare")
    seed.add_argument("directory", type=Path)
    seed.add_argument("receipt", type=Path)
    commands.add_parser("verify").add_argument("directory", type=Path)
    args = parser.parse_args()
    with sync_playwright() as engine:
        if args.command == "prepare":
            prepare(engine, args.directory, args.receipt)
        else:
            verify(engine, args.directory)


if __name__ == "__main__":
    main()
