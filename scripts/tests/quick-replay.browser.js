(async () => {
  const game = window.__game.getState();
  const {stageProfile} = await import('/src/lib/learningStage.ts');
  await game.setLearningProfile(stageProfile('discover'));
  game.setGuideAutomatic(false);
  const schedule = window.setTimeout;
  const cancel = window.clearTimeout;
  const pending = new Set();
  // Hold the opening cue until the child gets a chance to press the real button.
  window.setTimeout = function (callback, delay, ...args) {
    if (delay !== 300 || !document.querySelector('.task .round')) return schedule(callback, delay, ...args);
    const id = schedule(callback, 10000, ...args);
    pending.add(id);
    return id;
  };
  window.clearTimeout = function (id) { pending.delete(id); cancel(id); };
  try {
    for (const [kind, selector] of [
      ['listen', '.replay'], ['wordpic', '.replay'], ['trace', '.trace-listen'], ['repeat', '.bubble'],
    ]) {
      game.go({name:'task', kind, practice:true, boardIndex:null, session:Date.now()});
      const deadline = performance.now() + 5000;
      while (!pending.size && performance.now() < deadline) await new Promise(r => schedule(r, 10));
      const button = document.querySelector('.task-' + kind + ' .round ' + selector);
      if (!button || !pending.size) throw Error(kind + ' 未准备好首句配音');
      const timers = [...pending];
      button.click();
      if (timers.some(id => pending.has(id))) throw Error(kind + ' 点播后仍会触发自动配音');
      game.go({name:'practice'});
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    }
    return {passed:true};
  } finally {
    window.setTimeout = schedule;
    window.clearTimeout = cancel;
  }
})()
