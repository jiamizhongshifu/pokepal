"""Use a separate Chrome profile with native tab visibility for the background journeys."""
import os
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from gameplay import require


@contextmanager
def background_browser(engine, profile):
    # Playwright's normal persistent context forces document.visibilityState to visible.
    executable = shutil.which('google-chrome') or shutil.which('google-chrome-stable')
    if sys.platform == 'darwin':
        executable = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
    elif sys.platform == 'win32':
        executable = os.path.join(os.environ['PROGRAMFILES'], 'Google', 'Chrome', 'Application', 'chrome.exe')
    require(executable and Path(executable).is_file(), '后台验收需要安装 Google Chrome。')
    port_file = profile / 'DevToolsActivePort'
    port_file.unlink(missing_ok=True)  # This is a disposable copy of the previous profile.
    with subprocess.Popen([executable, '--headless', '--no-first-run', '--no-default-browser-check',
                           '--remote-debugging-port=0', f'--user-data-dir={profile}', 'about:blank'],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as chrome:
        try:
            deadline = time.monotonic() + 15
            while not port_file.exists():
                require(chrome.poll() is None and time.monotonic() < deadline, '独立 Chrome 未启动。')
                time.sleep(.05)
            port = port_file.read_text().splitlines()[0]
            with engine.chromium.connect_over_cdp(f'http://127.0.0.1:{port}', no_defaults=True) as browser:
                yield browser.contexts[0]
        finally:
            chrome.terminate()


def play_previous_online(context, page, baseline):
    # The public alias has already moved. Until the tab hides, replay only the release manifest
    # captured from production before upload. Game assets and audio always use the real network.
    page.evaluate("""previous => {
      const fetch = window.fetch;
      window.fetch = function(input, ...args) {
        const url = new URL(input instanceof Request ? input.url : input, location.href);
        if (url.origin === location.origin && url.pathname === '/release.json' && url.searchParams.has('check')) {
          window.qaPreviousChecked = previous.id;
          return Promise.resolve(Response.json(previous));
        }
        return fetch.call(this, input, ...args);
      };
      const restore = event => {
        if (event.isTrusted && document.hidden) {
          window.fetch = fetch;
          document.removeEventListener('visibilitychange', restore);
        }
      };
      document.addEventListener('visibilitychange', restore);
    }""", baseline['previous'])
    context.set_offline(False)
    page.wait_for_function("id => window.qaPreviousChecked === id && sessionStorage.getItem('pokepal-auto-update-state') === 'latest'",
                           arg=baseline['previous']['id'])


def return_to_question(context, page, baseline, away_seconds):
    page.bring_to_front()
    # Advance only the calendar clock. Audio, timers, and tab visibility stay under Chrome's control.
    if away_seconds > 60:
        page.clock.set_system_time(datetime.now(timezone.utc))
    page.evaluate("""() => { window.qaVisibility = [];
      document.addEventListener('visibilitychange', e => {
        if (e.isTrusted) window.qaVisibility.push({state: document.visibilityState, at: Date.now()});
      });
    }""")
    other = context.new_page()
    try:
        other.bring_to_front()
        page.wait_for_function("document.hidden && window.qaVisibility.at(-1)?.state === 'hidden'")
        hidden_since = time.monotonic()
        # Query outside the old tab while it is still hidden. Its own updater must discover the release on return.
        response = context.request.get(baseline['origin'] + '/release.json?background=' + str(time.time_ns()))
        try:
            require(response.ok and response.json() == baseline['candidate'], '后台期间正式网址尚未返回本次新版。')
        finally:
            response.dispose()
        hidden_at = page.evaluate("window.qaVisibility.at(-1).at")
        if away_seconds > 60:
            page.clock.set_system_time(datetime.fromtimestamp(hidden_at / 1000 + away_seconds, timezone.utc))
        else:
            time.sleep(away_seconds)
        require(page.evaluate("document.hidden && !sessionStorage.getItem('pokepal-auto-update')"),
                '切回前旧页面已换版。')
        page.bring_to_front()
        page.wait_for_function("!document.hidden && window.qaVisibility?.at(-1)?.state === 'visible'")
        events = page.evaluate('window.qaVisibility')
        require([e['state'] for e in events] == ['hidden', 'visible'] and
                events[1]['at'] - events[0]['at'] >= away_seconds * 1000,
                '没有观察到完整的后台、前台切换。')
        return {'visibility': events, 'awaySeconds': away_seconds, 'wallSeconds': round(time.monotonic() - hidden_since, 2),
                'availableRelease': baseline['candidate']['id']}
    finally:
        other.close()
