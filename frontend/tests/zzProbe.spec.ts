import { expect, test } from './fixtures'

// Temporary: shows that one failed shard turns the required check red. Reverted next.
test('fails on purpose', () => {
  expect(1).toBe(2)
})
