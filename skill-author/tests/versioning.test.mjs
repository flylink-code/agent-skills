import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync, execFileSync } from 'node:child_process';

const cli = fileURLToPath(new URL('../scripts/new-skill.mjs', import.meta.url));

function tempDir(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'skill-version-test-'));
  t.after(() => {
    assert.equal(path.dirname(root), path.resolve(os.tmpdir()));
    assert.ok(path.basename(root).startsWith('skill-version-test-'));
    fs.rmSync(root, { recursive: true, force: true });
  });
  return root;
}

function run(args, status = 0) {
  const res = spawnSync(process.execPath, [cli, ...args], { encoding: 'utf8' });
  assert.equal(res.status, status, res.error?.message || res.stdout + res.stderr);
  return res.stdout;
}

function git(root, args) {
  return execFileSync('git', args, { cwd: root, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();
}

function initRepo(root) {
  git(root, ['init', '-q']);
  git(root, ['config', 'user.email', 'test@example.invalid']);
  git(root, ['config', 'user.name', 'Test']);
  git(root, ['add', '-A']);
  git(root, ['commit', '-qm', 'fixture']);
}

function writeSkill(root, name, opts = {}) {
  const {
    version = '0.1.0',
    metadata = true,
    changelog = true,
    topVersion = version,
    date = '未发布',
  } = opts;
  const dir = path.join(root, name);
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(
    path.join(dir, 'SKILL.md'),
    `---\nname: ${name}\ndescription: >-\n  测试技能，用于验证版本检查。Use when the user asks to test versioning.\n${
      metadata ? `metadata:\n  version: "${version}"\n` : ''
    }---\n\n# ${name}\n`,
    'utf8'
  );
  if (changelog) {
    fs.writeFileSync(
      path.join(dir, 'CHANGELOG.md'),
      `# 更新记录\n\n## [${topVersion}] - ${date}\n\n- 基线。\n`,
      'utf8'
    );
  }
  fs.writeFileSync(
    path.join(root, 'README.md'),
    `# test\n\n| 技能 | 用途 |\n| --- | --- |\n| [\`${name}\`](${name}/) | 测试 |\n`,
    'utf8'
  );
}

test('合法版本与 CHANGELOG 通过 check', (t) => {
  const root = tempDir(t);
  writeSkill(root, 'demo-skill');
  const out = run(['check', root]);
  assert.match(out, /通过：0 个错误，0 个警告/);
});

test('缺 metadata.version 报错', (t) => {
  const root = tempDir(t);
  writeSkill(root, 'demo-skill', { metadata: false });
  const out = run(['check', root], 1);
  assert.match(out, /缺 metadata\.version/);
});

test('非法 SemVer 报错', (t) => {
  const root = tempDir(t);
  writeSkill(root, 'demo-skill', { version: '1.0', topVersion: '1.0' });
  const out = run(['check', root], 1);
  assert.match(out, /不是合法 SemVer/);
});

test('缺 CHANGELOG.md 报错', (t) => {
  const root = tempDir(t);
  writeSkill(root, 'demo-skill', { changelog: false });
  const out = run(['check', root], 1);
  assert.match(out, /缺 CHANGELOG\.md/);
});

test('CHANGELOG 首条与 metadata.version 不一致报错', (t) => {
  const root = tempDir(t);
  writeSkill(root, 'demo-skill', { version: '0.2.0', topVersion: '0.1.0' });
  const out = run(['check', root], 1);
  assert.match(out, /CHANGELOG 首条 0\.1\.0 ≠ metadata\.version 0\.2\.0/);
});

test('tag 必须命名为 <skill>/v<semver>，并支持 release 校验与取回', (t) => {
  const root = tempDir(t);
  writeSkill(root, 'demo-skill');
  initRepo(root);
  git(root, ['tag', 'demo-skill-v0.1.0']);
  const bad = run(['check', root], 1);
  assert.match(bad, /不符合 <skill>\/v<semver>/);

  git(root, ['tag', '-d', 'demo-skill-v0.1.0']);
  git(root, ['tag', 'demo-skill/v0.1.0']);
  run(['check', root, '--release']);

  const shown = git(root, ['show', 'demo-skill/v0.1.0:demo-skill/SKILL.md']);
  assert.match(shown, /name: demo-skill/);
  const zip = path.join(root, 'demo-skill-0.1.0.zip');
  git(root, ['archive', '--format=zip', '-o', zip, 'demo-skill/v0.1.0', 'demo-skill/']);
  assert.ok(fs.statSync(zip).size > 0);
});

test('未打 tag 写发布日期告警，--release 无 tag 报错', (t) => {
  const root = tempDir(t);
  writeSkill(root, 'demo-skill', { date: '2026-12-10' });
  initRepo(root);
  const out = run(['check', root]);
  assert.match(out, /还没有 tag .*未发布版本不写日期/);
  const rel = run(['check', root, '--release'], 1);
  assert.match(rel, /--release 要求当前版本已打 tag/);
});

test('已打 tag 但 CHANGELOG 仍标「未发布」告警', (t) => {
  const root = tempDir(t);
  writeSkill(root, 'demo-skill');
  initRepo(root);
  git(root, ['tag', 'demo-skill/v0.1.0']);
  const out = run(['check', root]);
  assert.match(out, /仍标「未发布」/);
});

test('bump 同步 metadata.version 与 CHANGELOG 首条', (t) => {
  const root = tempDir(t);
  writeSkill(root, 'demo-skill');
  run(['bump', root, 'demo-skill', 'patch']);
  assert.match(fs.readFileSync(path.join(root, 'demo-skill/SKILL.md'), 'utf8'), /version: "0\.1\.1"/);
  assert.match(fs.readFileSync(path.join(root, 'demo-skill/CHANGELOG.md'), 'utf8'), /## \[0\.1\.1\] - 未发布/);
  run(['check', root]);
});

test('new 预览不写入，check 区分未填骨架和已完成的纯文本技能', (t) => {
  const root = tempDir(t);
  const readme = path.join(root, 'README.md');
  const table = '| 技能 | 用途 |\n| --- | --- |\n';
  fs.writeFileSync(readme, table);
  const args = ['new', root, 'text-skill'];
  run([...args, '--dry-run']);
  assert.deepEqual(fs.readdirSync(root), ['README.md']);
  assert.equal(fs.readFileSync(readme, 'utf8'), table);
  run(args);
  assert.match(run(['check', root]), /0 个错误，2 个警告/);
  const entry = path.join(root, 'text-skill', 'SKILL.md');
  const generated = fs.readFileSync(entry, 'utf8');
  assert.ok(!generated.includes('scripts/text-skill.mjs'));
  const description = '用于评审文档里的术语一致性。';
  for (const file of [entry, readme]) {
    fs.writeFileSync(file, fs.readFileSync(file, 'utf8').replace(/\[TODO: [^\]]+\]/, description));
  }
  assert.match(run(['check', root]), /0 个错误，1 个警告/);
  const frontmatter = fs.readFileSync(entry, 'utf8').split('\n# ')[0];
  fs.writeFileSync(entry, `${frontmatter}\n# 术语检查\n\n对照术语表列出不一致的位置和推荐写法。\n`);
  assert.match(run(['check', root]), /0 个错误，0 个警告/);
});

test('new 生成版本与 CHANGELOG，init 可给老技能补基线', (t) => {
  const root = tempDir(t);
  fs.mkdirSync(root, { recursive: true });
  fs.writeFileSync(root + '/README.md', '# test\n\n| 技能 | 用途 | 主要文件 |\n| --- | --- | --- |\n', 'utf8');
  run(['new', root, 'fresh-skill', '--desc', '测试新建技能。Use when the user asks to test new.']);
  assert.match(fs.readFileSync(path.join(root, 'fresh-skill/SKILL.md'), 'utf8'), /version: "0\.1\.0"/);
  assert.ok(fs.existsSync(path.join(root, 'fresh-skill/CHANGELOG.md')));
  assert.match(fs.readFileSync(root + '/README.md', 'utf8'), /\[`fresh-skill`\]\(fresh-skill\/\) \| .+ \| — \|/);
  run(['check', root]);

  const old = tempDir(t);
  writeSkill(old, 'old-skill', { metadata: false, changelog: false });
  const out = run(['init', old]);
  assert.match(out, /metadata\.version = "0\.1\.0"/);
  assert.ok(fs.existsSync(path.join(old, 'old-skill/CHANGELOG.md')));
  run(['check', old]);
  const again = run(['init', old]);
  assert.match(again, /已有版本 0\.1\.0，保留/);
});
