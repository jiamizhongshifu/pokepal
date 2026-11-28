"""Exercise the old app using its normal child controls while an actual release is pending."""
import re
import time
from pathlib import Path

from background import play_previous_online, return_to_question
from gameplay import completed_voice, enter_minigame, read_save, require, retained

HERE = Path(__file__).resolve().parent


def until(page, probe, message, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        page.wait_for_timeout(75)
    raise RuntimeError(message)


def pending(page):
    return page.evaluate("""() => sessionStorage.getItem('pokepal-auto-update-state') === 'ready' &&
      !sessionStorage.getItem('pokepal-auto-update')""")


def question(page, selector):
    node = page.locator(selector).element_handle()
    text = node.evaluate("""el => ({
      prompt: (el.querySelector('h1 [lang=en], .round-card h2') ?? el.querySelector('h1'))?.innerText,
      options: Array.from(el.querySelectorAll('.choice, .learning-choices button[aria-label^="选择"]'),
                          b => b.getAttribute('aria-label')),
      round: document.querySelector('.round-progress')?.getAttribute('aria-label')
    })""")
    require(text['round'], "页面未显示当前题号。")
    return node, text


def listening_position(page):
    label = page.locator(".task-listen .round-progress").get_attribute("aria-label")
    index, total = map(int, re.findall(r"\d+", label))
    require(total > 1, "测试应实际完成一组小游戏题目。")
    return index, total


def answer_round(page, index, total):
    group = page.get_by_role("group", name=f"第 {index} 题，共 {total} 题", exact=True)
    group.wait_for()
    prompt = page.locator(".listen-round h1").inner_text()
    done = page.get_by_role("button", name="再选一个小游戏")

    # Keep the original buttons: a locator for any enabled choice can resolve to the next round.
    choices = page.locator(".listen-round .choice").element_handles()
    require(choices, f"小游戏第 {index} 题没有选项。")
    for choice in choices:
        choice.press("Enter")
        page.wait_for_function("b => !b.isConnected || b.matches('.right, .eliminated')", arg=choice)
        if not choice.evaluate("b => b.matches('.eliminated')"):
            break
    until(page, lambda: not group.count() or done.is_visible(), f"小游戏第 {index} 题未能正常结算。")
    return prompt


def finish_review(page):
    done = page.get_by_role("button", name="回到学习路线", exact=True)
    round_ui = page.locator(".learning-round")
    deadline = time.monotonic() + 90
    while not done.is_visible():
        require(time.monotonic() < deadline, "复习未能正常完成。")
        next_word = round_ui.locator(".round-pace.is-next")
        target = round_ui.locator("button.is-explained:enabled")
        show = round_ui.get_by_role("button", name="帮我认识", exact=True)
        if next_word.is_visible():
            next_word.click()
        elif target.count():
            target.first.click()
        elif show.is_visible():
            show.click()
        elif round_ui.locator(".learning-skip").is_visible():
            raise RuntimeError("复习配音未播放，不能跳过词条取得星星。")
        else:
            page.wait_for_timeout(100)


def daily_result(save):
    daily = save['daily']
    return {key: daily.get(key) for key in ('date', 'tasksCompleted', 'participated', 'boardDone', 'goalDone')}


def play_pending(context, page, baseline, responses, activity, evidence, away_seconds=None):
    page.locator(".start-go").press("Enter")
    if activity == 'practice':
        enter_minigame(page)
        selector = ".listen-round"
    else:
        page.locator(".path-stop.kind-review .stop-go").press("Enter")
        selector = ".learning-review .learning-round"
        page.locator(selector).wait_for(state="attached")
        dismiss = page.locator(".learning-review .guide-dismiss")
        if dismiss.is_visible():
            dismiss.click()
        page.get_by_role("button", name="慢一点", exact=True).click()

    before = read_save(page)
    rounds = []
    if away_seconds is not None:
        play_previous_online(context, page, baseline)
        if activity == 'practice':
            index, total = listening_position(page)
            require(index == 1, "旧版小游戏应从第一题开始。")
            rounds.append(answer_round(page, index, total))
            page.get_by_role("group", name=f"第 2 题，共 {total} 题", exact=True).wait_for()
    original, first = question(page, selector)
    details = {"firstQuestion" if away_seconds is None else "questionBeforeBackground": first}
    if away_seconds is not None:
        details['background'] = return_to_question(context, page, baseline, away_seconds)
    else:
        if activity == 'practice':
            page.evaluate((HERE / 'during-voice.browser.js').read_text())
        context.set_offline(False)

    overlap = activity == 'practice' and away_seconds is None
    if overlap:
        until(page, lambda: page.evaluate("() => window.__releaseTiming.id") == baseline['candidate']['id'],
              "小游戏进行中未收到本次真实发布清单。", 20)
    else:
        def ready_on_question():
            require(page.locator(selector).count() and not page.evaluate("sessionStorage.getItem('pokepal-auto-update')"),
                    "完成当前题目前就已自动换版。")
            return pending(page)
        until(page, ready_on_question, "回到当前题目后未发现新版。", 40)
    def require_original():
        current = question(page, selector)[1]
        require(original.evaluate("el => el.isConnected") and current == first,
                f"当前题目已改变：预期 {first}，实际 {current}。")

    require_original()
    if activity == 'practice':
        replay = original.query_selector("button.replay")
        require(replay and replay.is_enabled(), f"重听前题目已作答：{first}")
        replay.click()
        details['voice'] = completed_voice(page, responses, final_prompt=first['prompt'], during_update=overlap)
    if overlap:
        details['manifestDelivered'] = page.evaluate("() => window.__releaseTiming.delivered")
        until(page, lambda: pending(page), "题目进行中未观察到新版准备就绪。", 40)
    require_original()
    page.screenshot(path=evidence/'pending.png')

    if activity == 'practice':
        index, total = listening_position(page)
        require(index == len(rounds) + 1, "继续答题时题号不连续。")
        rounds.extend(answer_round(page, number, total) for number in range(index, total + 1))
        details['rounds'] = rounds
        result = page.get_by_role("button", name="再选一个小游戏")
    else:
        finish_review(page)
        result = page.get_by_role("button", name="回到学习路线", exact=True)
    require(pending(page), "离开结算页前网页已尝试换版。")
    def committed():
        save = read_save(page)
        if activity == 'practice':
            ok = save['daily']['tasksCompleted'] == before['daily']['tasksCompleted'] + 1
        else:
            ok = save['path'].get('reviews', 0) == before['path'].get('reviews', 0) + 1
        return save if ok else None
    settled = until(page, committed, "结算页没有写入本局完成记录。")
    require(before['learning']['records'] != settled['learning']['records'], "本局没有新增学习进度。")
    kind = 'listen' if activity == 'practice' else 'review'
    require(kind in settled['daily']['participated'], "本局没有记录当天参与。")
    expected = {**retained(settled), 'stars': baseline['progress']['stars'] + int(activity == 'review')}
    details['beforeDaily'] = daily_result(before)
    details['settledDaily'] = daily_result(settled)
    details['beforeStars'] = baseline['progress']['stars']
    details['beforeReviews'] = before['path'].get('reviews', 0)
    details['settledReviews'] = settled['path'].get('reviews', 0)
    details['changedWords'] = [key for key, record in settled['learning']['records'].items()
                               if before['learning']['records'].get(key) != record]
    page.screenshot(path=evidence/'settled.png')

    if activity == 'practice':
        result.click()
        page.locator(".practice-options").wait_for()
        require(pending(page), "只返回小游戏列表时就已换版。")
        result = page.locator(".practice-screen").get_by_role("button", name="返回", exact=True)
    # The old document must still own this click. The app, not the test, opens the update entry.
    result.evaluate("""button => button.addEventListener('click', () => {
      window.addEventListener('pagehide', () => {
        if (document.querySelector('.path-tools'))
          sessionStorage.setItem('qa-return-to-path', String(performance.timeOrigin));
      }, {once: true});
    }, {once: true})""")
    details['oldDocument'] = page.evaluate("() => String(performance.timeOrigin)")
    result.press("Enter")
    return expected, details
