import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { validateSave } from '../../src/lib/saveValidation';
import { prepareForPlay } from '../../src/lib/saveLifecycle';
import { learningPath, pathStars } from '../../src/lib/learningPath';

test('the historical release fixture retains its earned progress when loaded by the candidate', () => {
  const file = new URL('./fixtures/release-upgrade.json', import.meta.url);
  const save = validateSave(JSON.parse(readFileSync(file, 'utf8')));
  prepareForPlay(save);
  assert.ok(save.learning);
  assert.equal(Object.values(save.learning.units).filter(unit => unit.completedAt).length, 24);
  assert.equal(Object.keys(save.learning.records).length, 55);
  assert.deepEqual(save.captures.map(friend => friend.id), [1001, 1281, 1211, 1331, 1261, 1031, 1141, 1051]);
  assert.equal(pathStars(learningPath(save), save), 29);
});
