import hashlib
import re
import time
from pathlib import Path
from urllib.parse import urlsplit


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def read_save(page):
    # Read the durable save, independently of the React state displayed in the report.
    return page.evaluate("""async () => {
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


def retained(saved):
    keys = ("learning", "captures", "dex", "path", "wordStats", "participation", "trainer", "balls", "energy")
    return {key: saved.get(key) for key in keys}


def progress(page):
    label = page.locator(".parent-path-summary .pchart-badge-pill").inner_text()
    counts = re.search(r"(\d+)\s*/\s*\d+", label)
    require(counts, f"家长页缺少路线星数：{label}")
    return {**retained(read_save(page)), "stars": int(counts[1])}


def enter_minigame(page):
    page.locator(".path-extra").get_by_role("button", name="小游戏").click()
    page.locator(".practice-option").filter(has_text="听一听").click()
    page.locator(".task-listen .practice-card").wait_for()
    dismiss = page.locator(".task-listen .guide-dismiss")
    if dismiss.is_visible():
        dismiss.click()


def play_minigame(page, responses):
    page.get_by_role("button", name="返回", exact=True).click()
    enter_minigame(page)
    page.locator(".task-listen .round-hear, .task-listen .replay").first.click()
    return completed_voice(page, responses)


class VoicePlaybackError(RuntimeError):
    def __init__(self, message, expected, current, events):
        super().__init__(message)
        self.evidence = {"expectedPrompt": expected, "currentPrompt": current, "events": events}


def completed_voice(page, responses, final_prompt=None, during_update=True):
    # Match an actual completed English utterance to its byte range in a real fetched recording pack.
    recordings = {}
    indexes, packs = {}, {}
    events, current = [], None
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
        events = [{**event, "line": recordings.get(event.get("digest"))}
                  for event in page.evaluate("() => window.__releaseVoiceEvents")]
        headings = page.locator(".listen-round h1 [lang=en]").all_text_contents()
        current = headings[0] if headings else None
        if final_prompt is not None and current != final_prompt:
            raise VoicePlaybackError(f"点播期间题目已从 {final_prompt} 变为 {current}。", final_prompt, current, events)
        for event in events:
            if event["line"] and event["status"] == "incomplete":
                raise VoicePlaybackError(f"英文录音未完整播放：{event['line']} ({event['reason']})",
                                         final_prompt, current, events)
        matched = [event for event in events if event["line"] and event["status"] == "complete"]
        if final_prompt is None and matched:
            return matched[0]
        instruction_key = f"en|{final_prompt}"
        for word in matched:
            if word["line"] != instruction_key and (not during_update or word["duringUpdate"]):
                for instruction in matched:
                    if instruction["started"] >= word["ended"] and instruction["line"] == instruction_key:
                        return {**word, "instruction": instruction}
        page.wait_for_timeout(150)
    raise VoicePlaybackError("未确认完整英文配音，请检查录音是否启动、自然结束，以及是否匹配线上配音包。",
                            final_prompt, current, events)
