"""Exercise the release checker itself with real Chrome input, decoding and audio output."""
import sys
from pathlib import Path

UPGRADE = Path(__file__).resolve().parents[1] / "online/upgrade"
sys.path.insert(0, str(UPGRADE))
from active_game import answer_round
from gameplay import VoicePlaybackError, completed_voice


def check_release_voice(browser, base):
    with browser.new_context() as context:
        page = context.new_page()
        page.goto(base + "/scripts/tests/fixtures/release-upgrade.json")
        page.set_content("""
          <div role="group" aria-label="第 1 题，共 2 题">题号</div>
          <div class="task-listen"><div class="listen-round">
            <h1><span lang="en">Find purple!</span></h1>
            <button class="choice">第一题</button><button class="replay">重听</button>
          </div></div>
          <script>
            window.choices = [];
            document.addEventListener('click', ({target}) => {
              if (!target.matches('.choice')) return;
              choices.push(target.textContent);
              target.classList.add('right');
              target.disabled = true;
              if (choices.length === 1) {
                // Render new choices while the previous progress label is still visible.
                target.outerHTML = '<button class="choice">第二题</button>';
                setTimeout(() => document.querySelector('[role=group]').ariaLabel = '第 2 题，共 2 题', 400);
              }
            });
          </script>""")
        answer_round(page, 1, 2)
        assert page.evaluate("choices") == ["第一题"], "发布验收误答了下一题"

        lines = ["en|Purple!", "en|Find purple!"]
        manifest = page.request.get(base + "/voice/manifest.json").json()
        pack = bytearray()
        index = {}
        for line in lines:
            clip = page.request.get(base + "/voice/" + manifest[line])
            assert clip.ok, line
            data = clip.body()
            index[line] = ["fixture", len(pack), len(data)]
            pack.extend(data)
        page.route("**/voice-online/index/fixture", lambda route: route.fulfill(json=index))
        page.route("**/voice-online/packs/fixture", lambda route: route.fulfill(body=bytes(pack)))
        responses = []
        page.on("response", lambda response: responses.append(response) if "/voice-online/" in response.url else None)
        # Let the audio thread run while the main thread is occupied immediately after native start.
        page.evaluate("""() => {
          const start = AudioBufferSourceNode.prototype.start;
          AudioBufferSourceNode.prototype.start = function (...args) {
            start.apply(this, args);
            const until = performance.now() + 110;
            while (performance.now() < until) {}
          };
        }""")
        page.evaluate((UPGRADE / "observe-voice.browser.js").read_text())
        for cut in [None, *lines]:
            page.locator(".replay").click()
            page.evaluate("""async ({lines, cut}) => {
              const ctx = new AudioContext();
              await ctx.resume();
              try {
                const index = await (await fetch('/voice-online/index/fixture')).json();
                const pack = await (await fetch('/voice-online/packs/fixture')).arrayBuffer();
                for (const line of lines) {
                  const [, offset, length] = index[line];
                  const source = ctx.createBufferSource();
                  source.buffer = await ctx.decodeAudioData(pack.slice(offset, offset + length));
                  source.connect(ctx.destination);
                  const ended = new Promise(resolve => source.addEventListener('ended', resolve, {once:true}));
                  const start = ctx.currentTime;
                  source.start();
                  if (line === cut) source.stop(start + source.buffer.duration / 2);
                  await ended;
                }
              } finally { await ctx.close(); }
            }""", {"lines": lines, "cut": cut})
            try:
                played = completed_voice(page, responses, final_prompt="Find purple!", during_update=False)
            except VoicePlaybackError as error:
                assert cut and any(event["line"] == cut and event.get("reason") == "stop"
                                   for event in error.evidence["events"]), error.evidence
            else:
                assert cut is None, f"发布验收放过了被截断的 {cut}"
                assert [played["line"], played["instruction"]["line"]] == lines
