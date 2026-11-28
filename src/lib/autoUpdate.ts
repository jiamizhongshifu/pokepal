import { checkOnlineUpdate, onlineUpdateEntry } from './onlineUpdate';

/** Prepare a new release in the background and open it once per tab at an eligible moment. */
export const AUTO_UPDATE_KEY = 'pokepal-auto-update';
export const RECHECK_MS = 2 * 60 * 1000;
export const RETRY_AFTER_ERROR_MS = 30 * 1000;
/** Away at least this long, the first minute back is a fresh start. */
export const AWAY_MS = 10 * 60 * 1000, RESUME_WINDOW_MS = 60 * 1000;
const VISIBILITY_RECHECK_MS = 5 * 1000;
export const freshStart = (awayMs: number) => awayMs >= AWAY_MS;

export interface UpdateState { ready?: string; tried?: string | null; safe: boolean }
/** Open the prepared release only when it is not the one this tab already tried to open, and the moment is safe. */
export const shouldOpen = ({ ready, tried, safe }: UpdateState) => !!ready && ready !== tried && safe;
export const shouldCheck = (last: number, now: number) => now - last >= RECHECK_MS;

/** Everything the updater touches in the browser, so the order of its steps can be tested. */
export interface UpdateEnv {
    check: () => Promise<{ id: string; changed: boolean }>;
    read: () => string | null; write: (id: string) => void; note: (state: string) => void;
    hidden: () => boolean; online: () => boolean; now: () => number; open: () => void;
}
const browserEnv = (loadedBuild: string): UpdateEnv => ({
    check: () => checkOnlineUpdate({ loadedBuild, workers: navigator.serviceWorker }),
    read: () => { try { return sessionStorage.getItem(AUTO_UPDATE_KEY); } catch { return null; } },
    write: id => { try { sessionStorage.setItem(AUTO_UPDATE_KEY, id); } catch { /* Without storage, still open once per page. */ } },
    // The last step reached, kept in this tab only, to explain a release that did not open.
    note: state => { try { sessionStorage.setItem(`${AUTO_UPDATE_KEY}-state`, state); } catch { /* Diagnostic only. */ } },
    hidden: () => document.hidden, online: () => navigator.onLine, now: () => Date.now(),
    open: () => location.assign(onlineUpdateEntry()),
});

/**
 * The "already opened" mark is written only immediately before the page is replaced: a failed save or a moment that
 * stopped being quiet leaves the release waiting, and it opens at the next quiet moment instead of never.
 */
export function createAutoUpdate({ isSafe, isSettled = isSafe, beforeOpen, env }: {
    isSafe: () => boolean;
    /** Whether this screen and its save may be reopened on return from a long break. */
    isSettled?: () => boolean;
    beforeOpen: () => Promise<void>; env: UpdateEnv;
}) {
    let ready: string | undefined, checking = false, opening = false, last = -Infinity, resumeUntil = -Infinity;
    const safe = () => !env.hidden() && (isSafe() || (env.now() < resumeUntil && isSettled()));
    const open = async () => {
        if (opening || !shouldOpen({ ready, tried: env.read(), safe: safe() })) return;
        opening = true;
        try { await beforeOpen(); } catch { opening = false; env.note('save-failed'); return; }
        if (!shouldOpen({ ready, tried: env.read(), safe: safe() })) { opening = false; env.note('not-quiet'); return; }
        env.write(ready!); env.note('opening'); env.open();
    };
    const check = async (force = false) => {
        if (checking || ready || env.hidden() || !env.online() || (!force && !shouldCheck(last, env.now()))) return;
        checking = true; last = env.now();
        try { const { id, changed } = await env.check(); env.note(changed ? 'ready' : 'latest'); if (changed) { ready = id; await open(); } }
        catch { last = env.now() - RECHECK_MS + RETRY_AFTER_ERROR_MS; env.note('check-failed'); /* A failed check never interrupts play; the parent page keeps the manual check. */ }
        finally { checking = false; }
    };
    /** Back after `awayMs` hidden: after a long break, allow settled screens in the next minute. */
    const resume = (awayMs: number) => { if (freshStart(awayMs)) resumeUntil = env.now() + RESUME_WINDOW_MS; };
    return { check, open, resume, changed: () => { if (ready) void open(); } };
}

export function installAutoUpdate({ loadedBuild, isSafe, isSettled, subscribe, beforeOpen }: {
    loadedBuild: string;
    /** True when leaving the page loses nothing: no lesson, game or save in progress. */
    isSafe: () => boolean;
    /** Whether the current screen may be reopened after a long break. */
    isSettled?: () => boolean;
    /** Called whenever the app state changes, so a waiting release opens as soon as the moment is safe. */
    subscribe: (listener: () => void) => () => void;
    /** Finish writing progress before the page is replaced. */
    beforeOpen: () => Promise<void>;
}) {
    if (!('serviceWorker' in navigator)) return () => { };
    const updater = createAutoUpdate({ isSafe, isSettled, beforeOpen, env: browserEnv(loadedBuild) });
    let hiddenAt = document.hidden ? Date.now() : -1;
    const visible = (force = false) => {
        if (document.hidden) { if (hiddenAt < 0) hiddenAt = Date.now(); return; }
        const awayMs = hiddenAt >= 0 ? Date.now() - hiddenAt : 0;
        if (hiddenAt >= 0) { updater.resume(awayMs); hiddenAt = -1; }
        void updater.check(force || awayMs >= VISIBILITY_RECHECK_MS); void updater.open();
    };
    const onVisibility = () => visible(false);
    const onOnline = () => visible(true);
    // When VitePWA's autoUpdate SW activates in the background, check immediately so the page switches at the next quiet moment.
    let hadController = !!navigator.serviceWorker.controller;
    const onControllerChange = () => {
        if (!hadController) { hadController = true; return; }
        void updater.check(true); void updater.open();
    };
    // A page left open and in view (a tablet on a stand, a desktop tab) still learns of a new release.
    const timer = setInterval(() => { if (!document.hidden) void updater.check(); }, RECHECK_MS);
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('online', onOnline);
    navigator.serviceWorker.addEventListener('controllerchange', onControllerChange);
    const unsubscribe = subscribe(updater.changed);
    void updater.check();
    return () => {
        clearInterval(timer);
        document.removeEventListener('visibilitychange', onVisibility);
        window.removeEventListener('online', onOnline);
        navigator.serviceWorker.removeEventListener('controllerchange', onControllerChange);
        unsubscribe();
    };
}

interface AppUpdateState {
    loaded: boolean;
    saveBusy: boolean;
    saveIssue: unknown;
    screen: { name: string; view?: string; station?: string };
    hasTrainer: boolean;
}

/** A long absence may refresh other settled screens, but an unfinished round and its return path stay together. */
export function settledOnReturn(s: AppUpdateState) {
    return !['task', 'practice', 'review'].includes(s.screen.name)
        && (!s.loaded || (!s.saveBusy && !s.saveIssue && s.hasTrainer));
}

/** Screens a page reload cannot interrupt: browse-only views and a returning child's welcome. */
export function quietMoment(s: AppUpdateState) {
    if (s.saveBusy || s.saveIssue) return false;
    if (!s.loaded) return true;
    if (s.screen.name === 'welcome') return s.hasTrainer;
    if (s.screen.name === 'home') return !s.screen.view && !s.screen.station;
    return s.screen.name === 'dex' || s.screen.name === 'dexDetail' || s.screen.name === 'stories' || s.screen.name === 'notebook';
}

/** Cloudflare Pages serves `/release-entry.html` as `/release-entry`. */
export const isUpdateEntry = (path: string) => path === '/release-entry' || path === '/release-entry.html';
/** After opening a release through its update entry, show the normal address again (bookmarks, home-screen icons). */
export function restoreEntryAddress() {
    if (isUpdateEntry(location.pathname)) try { history.replaceState(history.state, '', '/'); } catch { /* Address only. */ }
}
