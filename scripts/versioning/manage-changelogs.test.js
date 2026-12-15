#!/usr/bin/env node

/**
 * Fixture tests for manage-changelogs.js
 *
 * Run: node manage-changelogs.test.js
 *
 * These live here rather than in a top-level tests/ directory because
 * .gitignore ignores `tests/*` and they need to be committed.
 */

import assert from 'assert';
import { absolutizeRelativeLinks } from './manage-changelogs.js';

const BASE = 'https://github.com/cosmos/evm/blob/v0.8.0';
const run = input => absolutizeRelativeLinks(input.split('\n'), 'cosmos/evm', 'v0.8.0').join('\n');

const cases = [
  [
    'repo-relative link',
    'Follow the [migration document](docs/migrations/v0.7.x_to_v0.8.0.md) for upgrade instructions.',
    `Follow the [migration document](${BASE}/docs/migrations/v0.7.x_to_v0.8.0.md) for upgrade instructions.`,
  ],
  ['leading ./', '[guide](./docs/a.md)', `[guide](${BASE}/docs/a.md)`],
  ['two links on one line', '[a](x.md) and [b](y.md)', `[a](${BASE}/x.md) and [b](${BASE}/y.md)`],
  ['https untouched', '[GHSA](https://github.com/cosmos/evm/security)', '[GHSA](https://github.com/cosmos/evm/security)'],
  ['mailto untouched', '[mail](mailto:a@b.c)', '[mail](mailto:a@b.c)'],
  ['anchor untouched', '[up](#v080)', '[up](#v080)'],
  ['root-relative untouched', '[page](/evm/latest)', '[page](/evm/latest)'],
  ['inline code untouched', '`[a](docs/x.md)` then [b](docs/y.md)', `\`[a](docs/x.md)\` then [b](${BASE}/docs/y.md)`],
  ['fenced code untouched', '```\n[a](docs/x.md)\n```', '```\n[a](docs/x.md)\n```'],
];

let pass = 0;
for (const [name, input, want] of cases) {
  assert.strictEqual(run(input), want, name);
  pass++;
}
console.log(`${pass} passed`);
