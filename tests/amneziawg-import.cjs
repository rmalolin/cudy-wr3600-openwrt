'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { test } = require('node:test');

const [file, target = 'vpn_demo'] = process.argv.slice(2);
assert.match(target, /^[a-zA-Z0-9_]{1,15}$/);
const source = fs.readFileSync(file, 'utf8');
new Function(source); // LuCI modules use a top-level return.

function block(start, end) {
	const i = source.indexOf(start);
	const j = source.indexOf(end, i);
	assert.ok(i >= 0 && j > i, 'unexpected LuCI module layout');
	return source.slice(i, j);
}

const handlers = new vm.Script([
	'String.prototype.format = function (arg) { return this.replace("%s", arg); };',
	block('function validateBase64', 'const stubValidator'),
	block('ss.parseConfig =', 'ss.handleConfigImport =')
].join('\n'));

// Only synthetic parser inputs. No key generation or network access.
const field = n => Buffer.alloc(32, n).toString('base64');
const profile = [
	'[Interface]', 'Address=192.0.2.2/32', 'DNS=192.0.2.53', 'MTU=1360', 'PrivateKey=' + field(1),
	'[Peer]', 'PublicKey=' + field(2), 'AllowedIPs=0.0.0.0/0', 'Endpoint=vpn.example:51820'
].join('\n');

async function run(input = profile, options = {}) {
	const section = options.section ?? target;
	const peers = Array.from({ length: options.count ?? 1 }, (_, i) => ({
		'.name': 'peer' + i, disabled: options.disabled ?? '0',
		public_key: field(3), preshared_key: field(4), persistent_keepalive: '25'
	}));
	const form = {};
	const error = { firstChild: {}, style: {} };
	const ss = {};
	let saves = 0;
	const s = {
		section,
		formvalue: () => field(1),
		getOption: k => ({ getUIElement: () => ({ setValue: v => { form[k] = v; } }) }),
		map: { save(cb) { cb?.(); saves++; } }
	};
	const uci = {
		sections(config, type, cb) {
			if (type !== 'amneziawg_' + section || config !== 'network') return [];
			if (cb) peers.forEach(cb);
			return peers;
		},
		add() { peers.push({ '.name': 'new' }); return 'new'; },
		set(config, id, k, v) {
			assert.equal(config, 'network');
			peers.find(p => p['.name'] === id)[k] = v;
		}
	};
	handlers.runInNewContext({
		s, ss, uci, _: text => text, confirm: () => options.confirm ?? true,
		stubValidator: { apply: () => true },
		getPublicAndPrivateKeyFromPrivate: async priv => options.rpcError ? {} : { priv, pub: field(7) }
	});
	await ss.handleApplyConfig('full', {
		querySelector: q => q === 'textarea' ? { value: input } : error,
		nextElementSibling: { querySelector: () => ({ click() {} }) }
	});
	return { peers, saves, form, error: error.firstChild.data };
}

test('replace one peer in place without replacing DNS or adding routes', async () => {
	const { peers, saves, form } = await run();
	assert.equal(peers.length, 1);
	assert.equal(saves, 1);
	assert.equal(peers[0]['.name'], 'peer0');
	assert.equal(peers[0].public_key, field(2));
	assert.equal(peers[0].preshared_key, null);
	assert.equal(peers[0].route_allowed_ips, '0');
	assert.equal(peers[0].allowed_ips.join(','), '0.0.0.0/0');
	assert.equal(peers[0].endpoint_host, 'vpn.example');
	assert.equal(peers[0].endpoint_port, '51820');
	assert.equal(peers[0].persistent_keepalive, '25');
	assert.equal(form.dns, undefined);
	assert.equal(form.mtu, '1360');
});

test('explicit settings override defaults while omitted MTU is retained', async () => {
	for (const value of ['off', '0', '19']) {
		const { peers, saves } = await run(profile + '\nPersistentKeepalive=' + value);
		assert.equal(saves, 1);
		assert.equal(peers[0].persistent_keepalive, value === '19' ? '19' : null);
	}
	const result = await run(profile.replace('MTU=1360\n', '') + '\nPresharedKey=' + field(5));
	assert.equal(result.form.mtu, undefined);
	assert.equal(result.peers[0].preshared_key, field(5));
});

test('reject unsafe imports and cancellation before modifying the form', async () => {
	const invalid = [
		profile + '\n[Peer]', profile + '\n[Interface]', profile + '\nPublicKey=' + field(6),
		profile.replace('Endpoint=', 'Missing='), profile.replace('51820', '0'),
		profile.replace('PublicKey=', 'Missing='), profile.replace('Address=', 'Missing='),
		profile.replace('AllowedIPs=', 'Missing='), profile.replace('0.0.0.0/0', '::/0'),
		profile.replace('1360', '1279'), profile.replace('1360', '8941')
	];
	const cases = invalid.map(value => [value, {}]);
	for (const opt of [{ count: 0 }, { count: 2 }, { disabled: '1' }, { confirm: false }, { rpcError: true }])
		cases.push([profile, opt]);
	for (const [value, opts] of cases) {
		const result = await run(value, opts);
		assert.equal(result.saves, 0);
		assert.deepEqual(result.form, {});
		assert.equal(result.peers.length, opts.count ?? 1);
		for (const peer of result.peers) assert.equal(peer.public_key, field(3));
		if (opts.confirm !== false) assert.ok(result.error);
	}
});

test('other interfaces retain the original import behaviour', async () => {
	const { peers, saves } = await run(profile, { section: target === 'other' ? 'third' : 'other' });
	assert.equal(saves, 1);
	assert.equal(peers.length, 2);
});
