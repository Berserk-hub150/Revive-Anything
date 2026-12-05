// Synthetic fixture: simulates a legacy dependency tied to Node 18.
const assert = require('node:assert/strict');
assert.equal(process.versions.node.split('.')[0], '18', 'legacy runtime required');
console.log('Legacy compatibility check passed');
