"""Exercise the old app using its normal child controls while an actual release is pending."""
import re
import time
from pathlib import Path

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


def finish_listening(page):
    rounds = []
    done = page.get_by_role("button", name="再选一个小游戏")
    progress = page.locator(".task-listen .round-progress")
    total = int(re.findall(r"\d+", progress.get_attribute("aria-label"))[-1])
    require(total > 1, "测试应实际完成一组小游戏题目。")
    for index in range(1, total+1):
        group = page.get_by_role("group", name=f"第 {index} 题，共 {total} 题", exact=True)
        group.wait_for()
        rounds.append(page.locator(".listen-round h1").inner_text())
        # The normal game eliminates a wrong choice and unlocks the remaining cards.
        def answer():
            if not group.count() or done.is_visible():
                return True
            choices = page.locator(".listen-round .choice:enabled:not(.eliminated)")
            if choices.count():
                choices.first.press("Enter")
            return False
        until(page, answer, f"小游戏第 {index} 题未能正常结算。")
    done.wait_for()
    return rounds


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


def play_pending(context, page, baseline, responses, activity, evidence):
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

    original, first = question(page, selector)
    before = read_save(page)
    details = {"firstQuestion": first}
    if activity == 'practice':
        page.evaluate((HERE / 'during-voice.browser.js').read_text())
    context.set_offline(False)
    if activity == 'practice':
        until(page, lambda: page.evaluate("() => window.__releaseTiming.id") == baseline['candidate']['id'],
              "小游戏进行中未收到本次真实发布清单。", 20)
        page.locator(".listen-round").get_by_role("button", name="再听一次", exact=True).click()
        details['voice'] = completed_voice(page, responses, final_prompt=first['prompt'])
        details['manifestDelivered'] = page.evaluate("() => window.__releaseTiming.delivered")
    until(page, lambda: pending(page), "题目进行中未观察到新版准备就绪。", 40)
    require(original.evaluate("el => el.isConnected") and question(page, selector)[1] == first,
            "更新准备期间题目被替换、选项改变或题号跳转。")
    page.screenshot(path=evidence/'pending.png')

    if activity == 'practice':
        details['rounds'] = finish_listening(page)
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
