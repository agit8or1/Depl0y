// Ceph Manager safety rules (mirrors backend/app/services/ceph.py). Run with `npm test`.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  installCommand, flattenOsdTree, osdDestroyProblem, monRemovalProblem,
  mgrRemovalProblem, mdsRemovalProblem, validCidr,
} from '../src/utils/ceph.js'

const tree = {
  root: {
    children: [
      { type: 'host', name: 'pve1', children: [
        { id: 0, name: 'osd.0', type: 'osd', status: 'up', in: 1 },
        { id: 1, name: 'osd.1', type: 'osd', status: 'down', in: 0 },
        { id: 4, name: 'osd.4', type: 'osd', status: 'up', in: 0 },
      ] },
      { type: 'host', name: 'pve2', children: [{ id: 2, name: 'osd.2', type: 'osd', status: 'down', in: 0 }] },
    ],
  },
}

test('flattens the PVE OSD tree with host, up and in', () => {
  const osds = flattenOsdTree(tree)
  assert.deepEqual(osds.map(o => [o.osd, o.host, o.up, o.in]),
    [[0, 'pve1', true, true], [1, 'pve1', false, false], [4, 'pve1', true, false], [2, 'pve2', false, false]])
})

test('OSD destroy is refused while in, up or on another node', () => {
  const by = Object.fromEntries(flattenOsdTree(tree).map(o => [o.osd, o]))
  assert.match(osdDestroyProblem(by[0], 'pve1'), /still IN/)
  assert.match(osdDestroyProblem(by[4], 'pve1'), /still UP/)
  assert.match(osdDestroyProblem(by[2], 'pve1'), /lives on node pve2/)
  assert.equal(osdDestroyProblem(by[1], 'pve1'), null)
})

test('monitor removal keeps the last monitor and quorum', () => {
  const m = (name, quorum = 1) => ({ name, host: name, quorum })
  assert.match(monRemovalProblem([m('a')], 'a', 'a'), /last Ceph monitor/)
  assert.match(monRemovalProblem([m('a'), m('b', 0), m('c')], 'a', 'a'), /break quorum/)
  assert.equal(monRemovalProblem([m('a'), m('b', 0), m('c')], 'b', 'b'), null)
  assert.equal(monRemovalProblem([m('a'), m('b'), m('c')], 'a', 'a'), null)
  assert.match(monRemovalProblem([m('a'), m('b')], 'b', 'a'), /runs on node b/)
})

test('manager and MDS removal', () => {
  assert.match(mgrRemovalProblem([{ name: 'a', host: 'a' }], 'a', 'a'), /last Ceph manager/)
  assert.match(mdsRemovalProblem([{ name: 'a', host: 'a' }], [{ name: 'cephfs' }], 'a', 'a'), /cephfs/)
  assert.equal(mdsRemovalProblem([{ name: 'a', host: 'a' }], [], 'a', 'a'), null)
})

test('install command and CIDR validation', () => {
  assert.equal(installCommand('reef', 'enterprise'), 'pveceph install --repository enterprise --version reef')
  assert.throws(() => installCommand('squid; reboot'))
  assert.ok(validCidr('10.10.10.0/24'))
  assert.ok(validCidr('fd00::/64'))
  assert.ok(!validCidr('10.10.10.0'))
  assert.ok(!validCidr('300.1.1.1/24'))
})
