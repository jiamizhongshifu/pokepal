// Arm after entering the old game's question offline. Only the delivery time of
// the real release check is controlled. Chrome fetches the manifest and worker normally.
(() => {
  const fetch = window.fetch.bind(window);
  const timing = {};
  window.__releaseTiming = timing;
  window.fetch = async (...args) => {
    const response = await fetch(...args);
    const url = new URL(response.url, location.href);
    if (url.origin === location.origin && url.pathname === '/release.json' &&
        url.searchParams.has('check') && !timing.id) {
      timing.id = (await response.clone().json()).id;
      await new Promise(resolve => {
        window.addEventListener('qa-prompt-start', event => {
          // Deliver halfway through the actual clip, using its decoded playback duration.
          setTimeout(() => {
            timing.delivered = performance.now();
            resolve();
          }, event.detail.seconds * 500);
        }, {once: true});
      });
    }
    return response;
  };
})()
