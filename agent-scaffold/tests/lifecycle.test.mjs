import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const cli = fileURLToPath(new URL('../scripts/scaffold.mjs', import.meta.url));
const skillMd = fileURLToPath(new URL('../SKILL.md', import.meta.url));
const templates = fileURLToPath(new URL('../templates', import.meta.url));
const begin = '<!-- agent-kit:begin -->';
const end = '<!-- agent-kit:end -->';
const hash = (file) => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const skillVersion = () => fs.readFileSync(skillMd, 'utf8').match(/^\s+version:\s*"([^"]+)"/m)[1];
const snapshot = (root) => fs.readdirSync(root, { recursive: true })
  .filter((rel) => fs.statSync(path.join(root, rel)).isFile())
  .sort()
  .map((rel) => [rel, fs.readFileSync(path.join(root, rel)).toString('base64')]);
function project(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'scaffold-test-'));
  t.after(() => {
    assert.equal(path.dirname(root), path.resolve(os.tmpdir()));
    assert.ok(path.basename(root).startsWith('scaffold-test-'));
    fs.rmSync(root, { recursive: true, force: true });
  });
  function run(cmd, args = [], status = 0) {
    const res = spawnSync(process.execPath, [cli, cmd, root, ...args], { encoding: 'utf8' });
    assert.equal(res.status, status, res.error?.message || res.stdout + res.stderr);
    return res.stdout;
  }
  return { root, run, at: (p) => path.join(root, p) };
}

for (const mode of ['project', 'workspace']) {
  for (const command of ['init', 'adopt']) {
    test(`${command} routes to installed task rules (${mode})`, (t) => {
      const { run, at } = project(t);
      if (command === 'adopt') fs.writeFileSync(at('AGENTS.md'), 'Local conventions\n');
      run(command, ['--mode', mode]);
      const router = fs.readFileSync(at('AGENTS.md'), 'utf8');
      const index = fs.readFileSync(at('agent/index.md'), 'utf8');
      assert.ok(router.trimEnd().split(/\r?\n/).length <= 60);
      assert.ok(router.includes('`agent/rules/00-global.md`'));
      const globalRule = fs.readFileSync(at('agent/rules/00-global.md'), 'utf8');
      assert.match(globalRule, /最多 2 轮/);
      assert.match(globalRule, /高危固件最多 3 轮/);
      assert.match(globalRule, /未关闭编号/);
      assert.match(globalRule, /停止自动修补/);
      const routes = [...index.matchAll(/`(agent\/rules\/[^`]+\.md)`/g)].map((match) => match[1]);
      const installed = fs.readdirSync(at('agent/rules')).map((file) => `agent/rules/${file}`);
      assert.deepEqual(routes.sort(), installed.sort());
      for (const match of router.matchAll(/`(agent\/[^`<>*]+\.md)`/g)) {
        assert.ok(fs.existsSync(at(match[1])), match[1]);
      }
    });
  }

  test(`init / extend / verify / uninstall (${mode})`, (t) => {
    const { root, run, at } = project(t);
    run('init', ['--mode', mode, '--dry-run']);
    assert.deepEqual(fs.readdirSync(root), []);
    run('init', ['--mode', mode]);
    const router = at('AGENTS.md');
    const manualRouter = Buffer.concat([fs.readFileSync(router), Buffer.from(`\n${begin} local ${end}`)]);
    fs.writeFileSync(router, manualRouter);
    const index = at('agent/index.md');
    const decisions = at('agent/context/decisions.md');
    const originalIndex = fs.readFileSync(index, 'utf8').replace(/\r?\n/g, '\r\n') + 'user index  ';
    const originalDec = fs.readFileSync(decisions, 'utf8') + '\nuser decision  \r\n\r\n';
    fs.writeFileSync(index, originalIndex);
    fs.writeFileSync(decisions, originalDec);
    const opts = ['--title', 'Release check', '--slug', 'release-check'];
    run('extend', [...opts, '--dry-run']);
    const rule = at('agent/rules/80-release-check.md');
    assert.ok(!fs.existsSync(rule));
    run('extend', opts);
    assert.equal(fs.readFileSync(index, 'utf8').replace(/\| Release check \| .*?\|\r?\n/, ''), originalIndex);
    assert.ok(fs.readFileSync(decisions, 'utf8').startsWith(originalDec));
    run('verify');
    run('uninstall', ['--dry-run']);
    assert.ok(fs.existsSync(rule));
    run('uninstall');
    assert.ok(!fs.existsSync(rule));
    assert.ok(fs.existsSync(index) && fs.existsSync(decisions));
    assert.deepEqual(fs.readFileSync(router), manualRouter);
  });
}

for (const existing of [false, true]) {
  test(`adopt preserves marker-external bytes (existing marker=${existing})`, (t) => {
    const { run, at } = project(t);
    const router = at('AGENTS.md');
    const prefix = Buffer.concat([Buffer.from('\ufeff前言\r\n\n\n\n'), Buffer.from([0xff]), Buffer.from('尾部  ')]);
    const suffix = existing ? Buffer.from('\r\n\n\n保留尾注  ') : Buffer.alloc(0);
    const original = Buffer.concat([prefix, existing ? Buffer.from(begin + 'old' + end) : Buffer.alloc(0), suffix]);
    fs.writeFileSync(router, original);
    run('adopt', ['--dry-run']);
    assert.deepEqual(fs.readFileSync(router), original);
    run('adopt');
    const installed = fs.readFileSync(router);
    assert.deepEqual(installed.subarray(0, installed.indexOf(begin)), prefix);
    assert.deepEqual(installed.subarray(installed.indexOf(end) + end.length), suffix);
    run('adopt');
    assert.deepEqual(fs.readFileSync(router), installed);
    run('verify');
    run('uninstall');
    assert.deepEqual(fs.readFileSync(router), Buffer.concat([prefix, suffix]));
  });
}

for (const malformed of [begin, end, end + begin, begin + end + begin + end]) {
  test(`reject malformed marker: ${malformed}`, (t) => {
    const { root, run, at } = project(t);
    fs.writeFileSync(at('AGENTS.md'), malformed);
    run('adopt', [], 1);
    assert.deepEqual(fs.readdirSync(root), ['AGENTS.md']);
    assert.equal(fs.readFileSync(at('AGENTS.md'), 'utf8'), malformed);
  });
}

test('forced refresh keeps each manual backup after uninstall', (t) => {
  const { run, at } = project(t);
  run('init');
  const rule = at('agent/rules/10-code.md');
  for (const edit of ['first edit', 'second edit']) {
    fs.writeFileSync(rule, edit);
    run('init', ['--force']);
  }
  run('uninstall');
  assert.equal(fs.readFileSync(rule + '.bak', 'utf8'), 'first edit');
  assert.equal(fs.readFileSync(rule + '.bak.1', 'utf8'), 'second edit');
});

test('manifest records skill version and template baseline', (t) => {
  const { run, at } = project(t);
  run('init');
  const manifest = JSON.parse(fs.readFileSync(at('agent/.manifest.json'), 'utf8'));
  assert.equal(manifest.skillVersion, skillVersion());
  assert.equal(typeof manifest.kitVersion, 'string');
  assert.equal(manifest.templateHashes['AGENTS.md'], hash(path.join(templates, 'AGENTS.template.md')));
  assert.equal(manifest.templateHashes['agent/rules/10-code.md'], hash(path.join(templates, 'rules/10-code.md')));
});

test('upgrade --check reports fresh install as current without writing', (t) => {
  const { root, run } = project(t);
  run('init');
  const before = snapshot(root);
  const out = run('upgrade', ['--check']);
  assert.match(out, /技能版本一致/);
  assert.match(out, /已是最新 · skill /);
  assert.deepEqual(snapshot(root), before);
});

test('upgrade --check separates outdated skill, safe template updates and local customization', (t) => {
  const { root, run, at } = project(t);
  run('init');
  const manifestPath = at('agent/.manifest.json');
  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  manifest.skillVersion = '0.1.0';
  manifest.kitVersion = '2.0.0';
  manifest.templateHashes['agent/rules/10-code.md'] = 'old-template-hash';
  fs.writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + '\n');
  const before = snapshot(root);
  const out = run('upgrade', ['--check']);
  assert.match(out, /技能可升级 · 0\.1\.0 → /);
  assert.match(out, /模板已更新，工程文件未改 · agent\/rules\/10-code\.md（可安全更新/);
  assert.deepEqual(snapshot(root), before);
  fs.appendFileSync(at('agent/rules/10-code.md'), '\nlocal rule\n');
  const custom = run('upgrade', ['--check']);
  assert.match(custom, /模板已更新，工程已定制 · agent\/rules\/10-code\.md（需人工合并）/);
});

test('upgrade --check reports outdated marker blocks for adopted projects', (t) => {
  const { run, at } = project(t);
  fs.writeFileSync(at('AGENTS.md'), '# Existing project\n');
  run('adopt');
  const manifest = JSON.parse(fs.readFileSync(at('agent/.manifest.json'), 'utf8'));
  assert.equal(manifest.agentsMdMode, 'marker');
  assert.equal(manifest.templateHashes['AGENTS.md'], undefined);
  fs.writeFileSync(at('AGENTS.md'), fs.readFileSync(at('AGENTS.md'), 'utf8').replace('## Agent 主路由（agent-kit）', '## 旧版路由'));
  const out = run('upgrade', ['--check']);
  assert.match(out, /AGENTS\.md marker 区块有更新/);
  run('adopt');
  assert.doesNotMatch(run('upgrade', ['--check']), /marker 区块有更新/);
});

test('upgrade --check explains legacy manifests that only contain kitVersion', (t) => {
  const { run, at } = project(t);
  run('init');
  const manifestPath = at('agent/.manifest.json');
  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  delete manifest.skillVersion;
  delete manifest.templateHashes;
  fs.writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + '\n');
  const out = run('upgrade', ['--check']);
  assert.match(out, /缺技能版本/);
  assert.match(out, /kitVersion .* 是生成体系版本，不等于技能版本/);
  assert.match(out, /缺模板基线/);
  assert.doesNotMatch(out, /已是最新/);
});

test('upgrade --check --recursive finds outdated child projects', (t) => {
  const { run, at } = project(t);
  run('init', ['--mode', 'workspace']);
  const init = spawnSync(process.execPath, [cli, 'init', at('projects/child')], { encoding: 'utf8' });
  assert.equal(init.status, 0, init.stderr);
  const childManifest = at('projects/child/agent/.manifest.json');
  const manifest = JSON.parse(fs.readFileSync(childManifest, 'utf8'));
  manifest.skillVersion = '0.1.0';
  fs.writeFileSync(childManifest, JSON.stringify(manifest, null, 2) + '\n');
  const out = run('upgrade', ['--check', '--recursive']);
  assert.match(out, /projects\/child · WARN/);
  assert.match(out, /技能可升级 · 0\.1\.0 → /);
});

test('verify and uninstall reject ambiguous boundaries before removing any files', (t) => {
  const { run, at } = project(t);
  fs.writeFileSync(at('AGENTS.md'), 'legacy\r\n');
  run('adopt');
  fs.writeFileSync(at('AGENTS.md'), end + begin);
  run('verify', [], 1);
  run('uninstall', [], 1);
  assert.ok(fs.existsSync(at('agent/.manifest.json')) && fs.existsSync(at('agent/index.md')));
});

test('--claude-bridge creates, preserves custom CLAUDE.md, and cleans up untouched bridge', (t) => {
  const { run, at } = project(t);
  run('init', ['--claude-bridge', '--dry-run']);
  assert.ok(!fs.existsSync(at('CLAUDE.md')));
  run('init', ['--claude-bridge']);
  assert.equal(fs.readFileSync(at('CLAUDE.md'), 'utf8'), '@AGENTS.md\n');
  run('verify');
  run('uninstall');
  assert.ok(!fs.existsSync(at('CLAUDE.md')));

  fs.writeFileSync(at('CLAUDE.md'), 'custom rules\n');
  run('init', ['--claude-bridge']);
  assert.equal(fs.readFileSync(at('CLAUDE.md'), 'utf8'), 'custom rules\n');
  run('init', ['--claude-bridge', '--force']);
  assert.equal(fs.readFileSync(at('CLAUDE.md'), 'utf8'), '@AGENTS.md\n');
  assert.equal(fs.readFileSync(at('CLAUDE.md.bak'), 'utf8'), 'custom rules\n');
});

test('verify handles CRLF frontmatter, checks extended rule budgets, dead links, and valid_until expiry', (t) => {
  const { run, at } = project(t);
  run('init');
  // CRLF frontmatter should not trigger missing status warning
  const reqPath = at('agent/context/requirements.md');
  const reqCrlf = fs.readFileSync(reqPath, 'utf8').replace(/\r?\n/g, '\r\n');
  fs.writeFileSync(reqPath, reqCrlf);
  const cleanOut = run('verify');
  assert.ok(!cleanOut.includes('缺 status frontmatter'), cleanOut);

  // Missing concrete fact-source path & expired valid_until trigger warnings
  fs.writeFileSync(
    reqPath,
    '---\r\nstatus: active\r\nupdated: 2025-01-01\r\nvalid_until: 2025-01-02\r\n---\r\n\r\n## 事实源\r\n- `docs/missing-spec.md`\r\n',
  );
  const warnOut = run('verify');
  assert.ok(warnOut.includes('事实源路径不存在：docs/missing-spec.md'), warnOut);
  assert.ok(warnOut.includes('已过 valid_until（2025-01-02）'), warnOut);

  // Extended rule exceeding 200 lines fails verify
  run('extend', ['--title', 'Long rule', '--slug', 'long-rule']);
  fs.writeFileSync(at('agent/rules/80-long-rule.md'), Array(205).fill('line').join('\n') + '\n');
  const overBudget = run('verify', [], 1);
  assert.ok(overBudget.includes('agent/rules/80-long-rule.md') && overBudget.includes('> 200'), overBudget);

  // Dead link in agent/index.md fails verify
  fs.writeFileSync(at('agent/rules/80-long-rule.md'), '# ok\n');
  fs.appendFileSync(at('agent/index.md'), '\n| dead | `agent/rules/99-missing.md` |\n');
  const deadOut = run('verify', [], 1);
  assert.ok(deadOut.includes('存在断链：agent/rules/99-missing.md'), deadOut);
});

test('verify locates real placeholders, respects examples and explicit applicability', t => {
  const { run, at } = project(t);
  fs.writeFileSync(at('Makefile'), '');
  assert.match(run('init'), /最小验证/);
  const initial = run('verify');
  assert.match(initial, /AGENTS.md:9 尚未填写/);
  assert.match(initial, /plan.md:.*尚未填写/);
  assert.match(initial, /可选代码地图/);
  fs.writeFileSync(at('AGENTS.md'), '根目录 `npm test`，待上板。\n```md\n【待填】\n```\n> （填写）\n');
  fs.writeFileSync(at('agent/context/hardware.md'), '---\nstatus: active\n---\n## 事实源\n纯软件工程，无独立硬件依赖。\n');
  const updated = run('verify', ['--verbose']);
  assert.doesNotMatch(updated, /AGENTS.md:\d+ 尚未填写|hardware.md:.*尚未填写|被手工改过/);
  assert.match(updated, /2 个受管文件已由工程定制/);
  assert.match(updated, /最近一次验证/);
  fs.appendFileSync(at('AGENTS.md'), '必读 `doc/CODE_MAP_INDEX.md`，运行 `node scripts/test.js`');
  assert.match(run('verify'), /明确引用的代码地图缺失/);
  assert.match(run('verify'), /脚本路径不存在/);
});

test('recursive verify follows nested workspaces, reports child errors and ignores build trees', t => {
  const { run, at } = project(t);
  run('init', ['--mode', 'workspace']);
  const child = 'projects/team/modules/controller';
  for (const dir of ['projects/team', child, 'build/ignore']) {
    const init = spawnSync(process.execPath, [cli, 'init', at(dir)]);
    assert.equal(init.status, 0);
  }
  fs.unlinkSync(at(`${child}/agent/index.md`));
  fs.mkdirSync(at('projects/empty'));
  fs.mkdirSync(at('projects/doc'));
  fs.writeFileSync(at('projects/doc/README.md'), 'docs');
  fs.mkdirSync(at('examples/sample'), { recursive: true });
  fs.writeFileSync(at('examples/sample/Makefile'), '');
  fs.writeFileSync(at('projects/team/README.md'), '');
  fs.appendFileSync(at('agent/index.md'), '\n`projects/team/README.md`\n');
  assert.doesNotMatch(run('verify'), /代码地图|缺失 agent\/index/);
  const found = run('detect', ['--recursive']);
  assert.match(found, /已接入 3 · 未接入 1 · 文档仓 1 · 骨架 1/);
  const out = run('verify', ['--recursive'], 1);
  assert.match(out, /projects\/team\/modules\/controller · ERROR/);
  assert.match(out, /复核入口：projects\/team/);
  assert.match(out, /缺少工程入口：modules\/controller/);
  assert.doesNotMatch(out, /build\/ignore/);
  fs.appendFileSync(at('agent/index.md'), '\n`projects/missing/AGENTS.md`\n');
  assert.match(run('verify', [], 1), /工程断链/);
});

test('invalid options fail before writing', t => {
  const { run, root } = project(t);
  for (const args of [['--recursive'], ['--mode', 'unknown'], ['--name'], ['--mode', '--force'], ['extra']]) run('init', args, 2);
  run('verify', ['--recurisve'], 2);
  run('upgrade', [], 2);
  run('upgrade', ['--dry-run'], 2);
  run('upgrade', ['--check', '--apply'], 2);
  run('upgrade', ['--check', '--dry-run'], 2);
  assert.deepEqual(fs.readdirSync(root), []);
});

test('nested gitlinks, shared remotes, uninitialized modules and read-only status', t => {
  const { root, at, run } = project(t);
  const source = project(t).root;
  function git(dir, ...args) {
    const result = spawnSync('git', ['-C', dir, '-c', 'protocol.file.allow=always', '-c', 'user.name=Test',
      '-c', 'user.email=test@example.org', '-c', 'commit.gpgSign=false', ...args], { encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
    return result.stdout.trim();
  }
  git(source, 'init');
  fs.writeFileSync(path.join(source, 'Makefile'), 'one');
  git(source, 'add', '.');
  git(source, 'commit', '-m', 'first');
  const first = git(source, 'rev-parse', 'HEAD');
  fs.writeFileSync(path.join(source, 'Makefile'), 'two');
  git(source, 'commit', '-am', 'second');
  git(root, 'init');
  run('init', ['--mode', 'workspace']);
  git(root, 'submodule', 'add', source, 'projects/product');
  const product = at('projects/product');
  git(product, 'submodule', 'add', source, 'modules/common');
  git(product, 'commit', '-am', 'add nested module');
  git(root, 'add', 'projects/product');
  git(at('projects/product/modules/common'), 'checkout', first);
  fs.appendFileSync(at('.gitmodules'), '\n[submodule "pending"]\n path = projects/pending\n url = ./unused\n');
  fs.appendFileSync(at('agent/index.md'), '\n`projects/pending/AGENTS.md`\n');
  const snapshot = () => fs.readdirSync(root, { recursive: true }).filter(file => fs.statSync(at(file)).isFile())
    .map(file => [file, fs.readFileSync(at(file)).toString('base64')]);
  const before = snapshot();
  const out = run('verify', ['--recursive']);
  assert.match(out, /子模块未初始化 · projects\/pending/);
  assert.match(out, /子模块版本偏移/);
  assert.match(out, /公共仓库存在不同版本/);
  assert.ok(out.includes(`projects/product/modules/common · ${first}`));
  assert.deepEqual(snapshot(), before);
});

test('extend --preset dual-review, duplicate/mixing guards, extend upgrade safety, and domain skill binding', t => {
  const { run, at } = project(t);
  run('init');
  run('extend', ['--preset', 'unknown-preset'], 2);
  run('extend', ['--preset', 'dual-review', '--body', 'custom'], 2);
  run('extend', ['--preset', 'dual-review', '--dry-run']);
  const rulePath = at('agent/rules/80-dual-model-review.md');
  assert.ok(!fs.existsSync(rulePath));
  run('extend', ['--preset', 'dual-review']);
  assert.ok(fs.existsSync(rulePath));
  const ruleText = fs.readFileSync(rulePath, 'utf8');
  assert.match(ruleText, /双模型独立盲审与跨仓基线锁定/);
  assert.match(ruleText, /最多 2 轮/);
  assert.match(ruleText, /高危固件最多 3 轮/);
  assert.match(ruleText, /首审/);
  assert.match(ruleText, /复审/);
  assert.match(ruleText, /直接引入的回归/);
  assert.match(ruleText, /构造畸形输入.*P3/);
  assert.match(ruleText, /P1 且数量持平或增加/);
  assert.match(ruleText, /停止自动修补/);
  const decText = fs.readFileSync(at('agent/context/decisions.md'), 'utf8');
  assert.ok(decText.includes('80-dual-model-review.md'));
  assert.ok(decText.includes('采用 dual-review 预设'));
  assert.ok(!decText.includes('**约定预算**'));
  // Duplicate preset rejected cleanly
  run('extend', ['--preset', 'dual-review'], 1);

  // Simulated index template update after extend must report manual merge (not safe overwrite)
  const manifestPath = at('agent/.manifest.json');
  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  manifest.templateHashes['agent/index.md'] = 'old-index-template-hash';
  fs.writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + '\n');
  const upOut = run('upgrade', ['--check']);
  assert.match(upOut, /含 extend 扩展记录.*agent\/index\.md（需人工合并）/);

  // Blockquotes, Example:, bulleted Example:, prose, HTML comments, excluded/status table rows, historical key, and hyphen-suffixed names must NOT trigger false binding
  fs.appendFileSync(
    at('AGENTS.md'),
    '\n> Example: general-app-rules-legacy\n- Example: general-app-rules\n历史记录中曾提到 general-app-rules。\n历史适用规范：general-app-rules\n| 排除 | general-app-rules |\n| 适用规范 | general-app-rules | 排除 |\n| 适用规范 | embedded-linux-rules | 历史 |\n<!-- general-app-rules -->\n不适用 embedded-linux-rules\n',
  );
  const unboundOut = run('verify', ['--verbose']);
  assert.match(unboundOut, /未显式绑定领域规范 Skill/);

  // Mixed include + multi-item exclude AND optional missing trailing pipe on table row
  fs.appendFileSync(
    at('AGENTS.md'),
    '\n适用规范：embedded-mcu-rules，排除 general-app-rules, embedded-linux-rules\n| 适用规范 | coding-standard\n',
  );
  const boundOut = run('verify');
  assert.match(boundOut, /已绑定规范 Skill · embedded-mcu-rules, coding-standard\r?\n/);

  // Replacing extended rule table row with HTML comment, bare 示例/Example row, excluded row, or unrelated 3-col path must STILL trigger missing-index warning
  const idxPath = at('agent/index.md');
  const origIdx = fs.readFileSync(idxPath, 'utf8');
  fs.writeFileSync(
    idxPath,
    origIdx.replace(
      /.*80-dual-model-review\.md.*\r?\n/,
      '<!-- `agent/rules/80-dual-model-review.md` -->\n| 示例 | `agent/rules/80-dual-model-review.md` |\n| Example | `agent/rules/80-dual-model-review.md` |\n| 排除 | `agent/rules/80-dual-model-review.md` |\n| 当前 | other | `agent/rules/80-dual-model-review.md` |\n',
    ),
  );
  assert.match(run('verify'), /扩展规则未在 agent\/index\.md 登记：agent\/rules\/80-dual-model-review\.md/);
  fs.writeFileSync(idxPath, origIdx);

  run('uninstall');
  assert.ok(!fs.existsSync(rulePath));
});

test('upgrade --apply safely updates untouched templates, markers and preset rules while preserving customizations', (t) => {
  const { root, run, at } = project(t);
  fs.writeFileSync(at('AGENTS.md'), '# Existing App\n\nCustom header\n');
  run('adopt');
  run('extend', ['--preset', 'dual-review']);

  // Simulate older skill version, outdated 00-global.md, customized 10-code.md, outdated marker, and outdated untouched dual-review preset
  const globalPath = at('agent/rules/00-global.md');
  const codePath = at('agent/rules/10-code.md');
  const presetPath = at('agent/rules/80-dual-model-review.md');
  fs.writeFileSync(globalPath, '# old global rule\n');
  fs.appendFileSync(codePath, '\n# local custom rule\n');
  const oldPreset = fs.readFileSync(presetPath, 'utf8').replace(/最多 2 轮/g, '无上限');
  fs.writeFileSync(presetPath, oldPreset);
  fs.writeFileSync(at('AGENTS.md'), fs.readFileSync(at('AGENTS.md'), 'utf8').replace('## Agent 主路由（agent-kit）', '## 旧版路由'));

  const manifestPath = at('agent/.manifest.json');
  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  const sha = (p) => crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex');
  manifest.skillVersion = '0.6.0';
  manifest.files['agent/rules/00-global.md'] = sha(globalPath);
  manifest.templateHashes['agent/rules/00-global.md'] = 'old-global-template';
  manifest.templateHashes['agent/rules/10-code.md'] = 'old-code-template';
  manifest.files['agent/rules/80-dual-model-review.md'] = sha(presetPath);
  fs.writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + '\n');

  // Check detects all 4 items
  const checkOut = run('upgrade', ['--check']);
  assert.match(checkOut, /AGENTS\.md marker 区块有更新/);
  assert.match(checkOut, /模板已更新，工程文件未改 · agent\/rules\/00-global\.md（可安全更新/);
  assert.match(checkOut, /模板已更新，工程已定制 · agent\/rules\/10-code\.md（需人工合并）/);
  assert.match(checkOut, /预设规则已更新，工程文件未改 · agent\/rules\/80-dual-model-review\.md（可安全更新/);

  // Dry-run does not modify disk
  const snapBefore = snapshot(root);
  const dryOut = run('upgrade', ['--apply', '--dry-run']);
  assert.match(dryOut, /将安全替换 AGENTS\.md marker 区块/);
  assert.match(dryOut, /将安全更新 · agent\/rules\/00-global\.md/);
  assert.match(dryOut, /将安全更新预设规则 · agent\/rules\/80-dual-model-review\.md/);
  assert.deepEqual(snapshot(root), snapBefore);

  // Apply updates untouched files & marker, preserves custom 10-code.md and outside-marker AGENTS.md bytes
  const applyOut = run('upgrade', ['--apply']);
  assert.match(applyOut, /已安全替换 AGENTS\.md marker 区块/);
  assert.match(applyOut, /已安全更新 · agent\/rules\/00-global\.md/);
  assert.match(applyOut, /已安全更新预设规则 · agent\/rules\/80-dual-model-review\.md/);
  assert.match(applyOut, /模板已更新，工程已定制 · agent\/rules\/10-code\.md（需人工合并）/);

  assert.match(fs.readFileSync(at('AGENTS.md'), 'utf8'), /^# Existing App\n\nCustom header\n/);
  assert.match(fs.readFileSync(at('AGENTS.md'), 'utf8'), /## Agent 主路由（agent-kit）/);
  assert.match(fs.readFileSync(globalPath, 'utf8'), /最多 2 轮/);
  assert.match(fs.readFileSync(presetPath, 'utf8'), /最多 2 轮/);
  assert.match(fs.readFileSync(codePath, 'utf8'), /# local custom rule/);

  // Re-running check only shows remaining customized file; skillVersion stays 0.6.0 until manual merge completes
  const afterCheck = run('upgrade', ['--check']);
  assert.doesNotMatch(afterCheck, /00-global\.md/);
  assert.doesNotMatch(afterCheck, /80-dual-model-review\.md/);
  assert.doesNotMatch(afterCheck, /marker 区块有更新/);
  assert.match(afterCheck, /10-code\.md（需人工合并）/);
  assert.equal(JSON.parse(fs.readFileSync(manifestPath, 'utf8')).skillVersion, '0.6.0');

  // Once the customized file's baseline is synced, upgrade --apply advances skillVersion and reaches up-to-date state
  const m2 = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  m2.templateHashes['agent/rules/10-code.md'] = hash(path.join(templates, 'rules/10-code.md'));
  fs.writeFileSync(manifestPath, JSON.stringify(m2, null, 2) + '\n');
  run('upgrade', ['--apply']);
  assert.equal(JSON.parse(fs.readFileSync(manifestPath, 'utf8')).skillVersion, '0.8.0');
  assert.match(run('upgrade', ['--check']), /已是最新 · skill 0\.8\.0/);
});
