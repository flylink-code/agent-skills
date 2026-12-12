#!/usr/bin/env node
/**
 * skill-author · 按本仓库约定新增、校验技能目录与独立版本
 *
 *   node new-skill.mjs new     <仓库目录> <name> --desc "作用一句话 + 何时用" [--force] [--dry-run]
 *   node new-skill.mjs check   <仓库目录> [--release]
 *   node new-skill.mjs list    <仓库目录>
 *   node new-skill.mjs version <仓库目录> [<skill>]
 *   node new-skill.mjs bump    <仓库目录> <skill> <major|minor|patch> [--note "变更说明"] [--dry-run]
 *   node new-skill.mjs init    <仓库目录> [<skill>...] [--version 0.1.0] [--dry-run]
 *
 * 约定：一个目录一个技能；目录名 == SKILL.md frontmatter 的 name；仓库根不放 SKILL.md；
 * 技能目录自包含；README 的「技能」表登记一行。
 * 版本：SKILL.md frontmatter `metadata.version` 用带引号的 SemVer 字符串；每个技能目录一份
 * CHANGELOG.md；Git tag 为 `<skill>/v<version>`。本脚本只读写工作树，不建 tag、不提交、不推送。
 */
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const ok = (m) => console.log(`  ✔ ${m}`);
const info = (m) => console.log(`  · ${m}`);
const warn = (m) => console.log(`  ! ${m}`);
const bad = (m) => console.log(`  ✘ ${m}`);
const head = (m) => console.log(`\n${m}`);

const NAME_RE = /^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/;
const BODY_WARN_LINES = 200;
const DEFAULT_BASELINE = '0.1.0';

// SemVer 2.0.0 的官方正则（不含锚点，便于组合）
const SEMVER_SRC =
  '(0|[1-9]\\d*)\\.(0|[1-9]\\d*)\\.(0|[1-9]\\d*)' +
  '(?:-((?:0|[1-9]\\d*|\\d*[A-Za-z-][0-9A-Za-z-]*)' +
  '(?:\\.(?:0|[1-9]\\d*|\\d*[A-Za-z-][0-9A-Za-z-]*))*))?' +
  '(?:\\+([0-9A-Za-z-]+(?:\\.[0-9A-Za-z-]+)*))?';
const SEMVER_RE = new RegExp(`^${SEMVER_SRC}$`);
const isSemver = (v) => typeof v === 'string' && SEMVER_RE.test(v);
const tagFor = (name, version) => `${name}/v${version}`;
const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

function readIf(p) {
  try {
    return fs.readFileSync(p, 'utf8');
  } catch {
    return null;
  }
}

function skillDirs(root) {
  return fs
    .readdirSync(root, { withFileTypes: true })
    .filter((e) => e.isDirectory())
    .map((e) => e.name)
    .filter((n) => !n.startsWith('.') && n !== 'node_modules')
    .filter((n) => fs.existsSync(path.join(root, n, 'SKILL.md')));
}

function parseFrontmatter(text) {
  const m = text.match(/^---\r?\n([\s\S]*?)\r?\n---/);
  if (!m) return null;
  const lines = m[1].split(/\r?\n/);
  const fm = {};
  for (let i = 0; i < lines.length; i++) {
    const kv = lines[i].match(/^([A-Za-z_-]+):\s*(.*)$/);
    if (!kv) continue;
    let v = kv[2].trim();
    if (/^[>|][+-]?\s*$/.test(v)) {
      const parts = [];
      let j = i + 1;
      while (j < lines.length && (/^\s+/.test(lines[j]) || lines[j].trim() === '')) {
        if (lines[j].trim()) parts.push(lines[j].trim());
        j++;
      }
      i = j - 1;
      v = parts.join(' ');
      fm[kv[1]] = v;
      continue;
    }
    if (kv[1] === 'metadata' && v === '') {
      const meta = {};
      let j = i + 1;
      while (j < lines.length && (/^\s+/.test(lines[j]) || lines[j].trim() === '')) {
        const sub = lines[j].match(/^\s+([A-Za-z0-9_.-]+):\s*(.*)$/);
        if (sub) meta[sub[1]] = sub[2].trim().replace(/^["']|["']$/g, '');
        j++;
      }
      i = j - 1;
      fm.metadata = meta;
      continue;
    }
    v = v.replace(/^["']|["']$/g, '');
    fm[kv[1]] = v;
  }
  return fm;
}

/** 在 frontmatter 里写入/更新 metadata.version，其余内容原样保留 */
function setMetadataVersion(text, version) {
  const m = text.match(/^---\r?\n([\s\S]*?)\r?\n---/);
  if (!m) return null;
  const eol = text.includes('\r\n') ? '\r\n' : '\n';
  const fmLines = m[1].split(/\r?\n/);
  const metaIdx = fmLines.findIndex((l) => /^metadata:\s*(\{\s*\})?\s*$/.test(l));
  if (metaIdx >= 0) {
    if (/^metadata:\s*\{\s*\}\s*$/.test(fmLines[metaIdx])) fmLines[metaIdx] = 'metadata:';
    let end = metaIdx + 1;
    while (end < fmLines.length && (/^\s+/.test(fmLines[end]) || fmLines[end].trim() === '')) end++;
    let verIdx = -1;
    for (let i = metaIdx + 1; i < end; i++) {
      if (/^\s+version:\s*/.test(fmLines[i])) {
        verIdx = i;
        break;
      }
    }
    if (verIdx >= 0) fmLines[verIdx] = `  version: "${version}"`;
    else fmLines.splice(metaIdx + 1, 0, `  version: "${version}"`);
  } else {
    fmLines.push('metadata:', `  version: "${version}"`);
  }
  return `---${eol}${fmLines.join(eol)}${eol}---` + text.slice(m[0].length);
}

const CHANGELOG_RE = new RegExp(`^##\\s+\\[?v?(${SEMVER_SRC})\\]?(?:\\s*[-—]\\s*(.*?))?\\s*$`);

function changelogEntries(text) {
  const out = [];
  for (const line of text.split(/\r?\n/)) {
    const m = line.match(CHANGELOG_RE);
    // 第 1 组是完整版本；SemVer 内部还有 5 组，日期在第 7 组
    if (m) out.push({ version: m[1], date: (m[7] || '').trim() });
  }
  return out;
}

function baselineChangelog(version, commit) {
  const ref = commit ? `，内容对应提交 \`${commit}\`` : '';
  return `# 更新记录\n\n## [${version}] - 未发布\n\n- 当前基线：首次纳入版本管理${ref}；此前无版本记录。\n`;
}

function prependChangelog(text, version, note) {
  const eol = text.includes('\r\n') ? '\r\n' : '\n';
  const entry = `## [${version}] - 未发布${eol}${eol}- ${note || '（填写本次变更）'}${eol}${eol}`;
  const m = text.match(/^#[^\r\n]*(?:\r?\n)+/);
  if (m) return text.slice(0, m[0].length) + entry + text.slice(m[0].length);
  return `# 更新记录${eol}${eol}${entry}${text}`;
}

function git(root, args) {
  try {
    return execFileSync('git', ['-C', root, ...args], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'ignore'],
    }).trim();
  } catch {
    return null;
  }
}

function repoCommit(root) {
  return git(root, ['rev-parse', '--short', 'HEAD']);
}

function repoTags(root) {
  const out = git(root, ['tag', '-l']);
  return out === null ? null : out.split(/\r?\n/).filter(Boolean);
}

// ------------------------------------------------------------------ new
const descriptionPlaceholder = '[TODO: 简述技能作用和适用场景。]';
const scopePlaceholder = '[TODO: 说明目标、必要输入和适用范围。]';
const actionsPlaceholder = '[TODO: 写出关键决策、实际可用的操作和需要确认的边界。]';
const verificationPlaceholder = '[TODO: 说明如何核对结果，以及无法完成时应报告什么。]';

function newSkill(root, name, opts) {
  head(`new · ${name}`);
  if (!NAME_RE.test(name)) {
    bad('名字必须是小写连字符（如 agent-scaffold），不能有空格/大写/下划线');
    return 2;
  }
  const dir = path.join(root, name);
  if (fs.existsSync(dir) && !opts.force) {
    bad(`目录已存在：${name}（要覆盖加 --force）`);
    return 1;
  }
  const desc = opts.desc?.trim().replace(/\s+/g, ' ') || descriptionPlaceholder;
  const version = DEFAULT_BASELINE;
  const body = `---
name: ${name}
description: >-
  ${desc}
metadata:
  version: "${version}"
---

# ${name}

${scopePlaceholder}

## 执行

${actionsPlaceholder}

## 验收

${verificationPlaceholder}
`;
  if (!opts.dryRun) {
    fs.mkdirSync(path.join(dir, 'scripts'), { recursive: true });
    fs.writeFileSync(path.join(dir, 'SKILL.md'), body, 'utf8');
    const cl = path.join(dir, 'CHANGELOG.md');
    if (!fs.existsSync(cl)) fs.writeFileSync(cl, baselineChangelog(version, repoCommit(root)), 'utf8');
  } else info('dry-run：预览以下变更');
  ok(`创建 ${name}/SKILL.md（metadata.version "${version}"）`);
  ok(`创建 ${name}/scripts/`);
  ok(`创建 ${name}/CHANGELOG.md（基线 ${version}）`);

  const readme = path.join(root, 'README.md');
  const text = readIf(readme);
  if (text) {
    if (text.includes(`[\`${name}\`](${name}/)`)) {
      info('README 技能表已有该行，未改');
    } else {
      const lines = text.split(/\r?\n/);
      const table = lines.findIndex((line) => /^\|\s*技能\s*\|/.test(line));
      if (table < 0 || !/^\|[\s:|-]+\|\s*$/.test(lines[table + 1] || '')) {
        warn('README 里找不到技能表，请手工加一行');
      } else {
        const cols = (lines[table].match(/\|/g) || []).length - 1;
        const cells = [`[\`${name}\`](${name}/)`, desc.replace(/\|/g, '\\|').slice(0, 160)];
        while (cells.length < cols) cells.push('—');
        const row = `| ${cells.join(' | ')} |`;
        let end = table + 2;
        while (end < lines.length && lines[end].startsWith('|')) end++;
        lines.splice(end, 0, row);
        if (!opts.dryRun) fs.writeFileSync(readme, lines.join(text.includes('\r\n') ? '\r\n' : '\n'), 'utf8');
        ok('README 技能表已加一行');
      }
    }
  } else {
    warn('没有 README.md，未登记');
  }

  head('下一步');
  info(`补全 ${name}/SKILL.md 的占位项，description 简述能力和适用场景`);
  info(`node new-skill.mjs check ${root}`);
  return 0;
}

// ------------------------------------------------------------------ version init
function initVersions(root, skills, opts) {
  head(`init · ${root}`);
  if (!isSemver(opts.version)) {
    bad(`--version 不是合法 SemVer：${opts.version}`);
    return 2;
  }
  const all = skillDirs(root);
  const targets = skills.length ? skills : all;
  const unknown = targets.filter((n) => !all.includes(n));
  if (unknown.length) {
    bad(`没有这些技能目录：${unknown.join(', ')}`);
    return 1;
  }
  const commit = repoCommit(root);
  let changed = 0;

  for (const name of targets) {
    const dir = path.join(root, name);
    const skillPath = path.join(dir, 'SKILL.md');
    const text = readIf(skillPath) || '';
    const fm = parseFrontmatter(text);
    if (!fm) {
      bad(`${name}: SKILL.md 缺 frontmatter，未改`);
      continue;
    }
    let version = fm.metadata?.version;
    if (version && isSemver(version)) {
      info(`${name}: 已有版本 ${version}，保留`);
    } else if (version) {
      bad(`${name}: 已有版本 "${version}" 不是合法 SemVer，未改（先人工修正）`);
      continue;
    } else {
      version = opts.version;
      const next = setMetadataVersion(text, version);
      if (!opts.dryRun) fs.writeFileSync(skillPath, next, 'utf8');
      ok(`${name}: metadata.version = "${version}"${opts.dryRun ? '（dry-run）' : ''}`);
      changed++;
    }

    const clPath = path.join(dir, 'CHANGELOG.md');
    if (fs.existsSync(clPath)) {
      const entries = changelogEntries(readIf(clPath) || '');
      if (entries.length) info(`${name}: CHANGELOG.md 已有记录（首条 ${entries[0].version}），保留`);
      else warn(`${name}: CHANGELOG.md 没有版本小节，保留原样`);
    } else {
      if (!opts.dryRun) fs.writeFileSync(clPath, baselineChangelog(version, commit), 'utf8');
      ok(`${name}: 创建 CHANGELOG.md（基线 ${version}）${opts.dryRun ? '（dry-run）' : ''}`);
      changed++;
    }
  }

  head(changed ? `完成：${changed} 处变更（未提交、未打 tag）` : '没有需要变更的技能');
  return 0;
}

// ------------------------------------------------------------------ check
function check(root, opts) {
  head(`check · ${root}`);
  let errs = 0;
  let warns = 0;

  if (fs.existsSync(path.join(root, 'SKILL.md'))) {
    bad('仓库根有 SKILL.md —— 会被装成 magpie-skill-<数字>，删掉它，放进技能目录');
    errs++;
  }

  const dirs = skillDirs(root);
  if (!dirs.length) {
    bad('没有任何技能目录（缺 <name>/SKILL.md）');
    return 1;
  }
  info(`技能 ${dirs.length} 个：${dirs.join(', ')}`);

  const readme = readIf(path.join(root, 'README.md')) || '';
  const tags = repoTags(root);
  if (opts.release && tags === null) {
    bad('--release 需要 git 仓库与 tag，但当前目录不是 git 仓库');
    errs++;
  }

  // 有内容却没有 SKILL.md 的目录：通常是把技能写漏了，check 不该静默放过
  const orphans = fs
    .readdirSync(root, { withFileTypes: true })
    .filter((e) => e.isDirectory() && !e.name.startsWith('.') && e.name !== 'node_modules')
    .map((e) => e.name)
    .filter((n) => !fs.existsSync(path.join(root, n, 'SKILL.md')));
  for (const name of orphans) {
    const inside = fs.readdirSync(path.join(root, name)).filter((f) => !f.startsWith('.'));
    if (!inside.length) continue;
    warn(`${name}/ 没有 SKILL.md，不会被当成技能：补一个，或把该目录移出仓库`);
    warns++;
  }

  const TRIGGER_RE = /use when|when the user|当用户|当需要|asks to|用于|适合在/i;

  for (const name of dirs) {
    const dir = path.join(root, name);
    const text = readIf(path.join(dir, 'SKILL.md')) || '';
    const fm = parseFrontmatter(text);

    if (!fm) {
      bad(`${name}: SKILL.md 缺 frontmatter`);
      errs++;
      continue;
    }
    if (!NAME_RE.test(name)) {
      bad(`${name}: 技能目录名必须是小写连字符格式`);
      errs++;
    }
    if (!fm.name) {
      bad(`${name}: frontmatter 缺 name`);
      errs++;
    } else if (fm.name !== name) {
      bad(`${name}: name="${fm.name}" 与目录名不一致`);
      errs++;
    }
    if (!fm.description || fm.description.length < 10) {
      bad(`${name}: description 太短（要写「作用 + 什么时候用」）`);
      errs++;
    } else if (fm.description === descriptionPlaceholder) {
      warn(`${name}: 请补全 description 的生成器占位项，并同步 README 技能表`);
      warns++;
    } else if (!TRIGGER_RE.test(fm.description)) {
      warn(`${name}: 请核对 description 是否说明了适用场景（如「用于…」或「Use when…」）`);
      warns++;
    }
    if ([scopePlaceholder, actionsPlaceholder, verificationPlaceholder].some((placeholder) => text.includes(placeholder))) {
      warn(`${name}: SKILL.md 正文仍有生成器占位项，请补全或删除不适用的部分`);
      warns++;
    }
    const lines = text.replace(/\n+$/, '').split(/\r?\n/).length;
    if (lines > BODY_WARN_LINES) {
      warn(`${name}: SKILL.md ${lines} 行 > ${BODY_WARN_LINES}，建议把细节挪到 references/`);
      warns++;
    }
    if (
      !readme.includes(`](${name}/)`) &&
      !readme.includes(`](${name})`) &&
      !readme.includes(`](${name}/SKILL.md)`)
    ) {
      warn(`${name}: README 技能表里没有这一行`);
      warns++;
    }
    const scripts = path.join(dir, 'scripts');
    if (fs.existsSync(scripts)) {
      const bad_ = fs
        .readdirSync(scripts)
        .filter((f) => !f.startsWith('.'))
        .filter((f) => !/\.(mjs|js|cjs|ps1|sh|py)$/.test(f));
      if (bad_.length) {
        warn(`${name}: scripts/ 里有非脚本文件 ${bad_.join(', ')}`);
        warns++;
      }
    }

    // ---------------- 独立版本 ----------------
    const version = fm.version || fm.metadata?.version;
    if (!version) {
      if (fm.version) {
        bad(`${name}: version 写在顶层了，约定位置是 metadata.version`);
      } else {
        bad(`${name}: 缺 metadata.version（在 SKILL.md frontmatter 里写 version: "x.y.z"）`);
      }
      errs++;
    } else if (!isSemver(version)) {
      bad(`${name}: metadata.version "${version}" 不是合法 SemVer（MAJOR.MINOR.PATCH）`);
      errs++;
    } else {
      const fmText = text.match(/^---\r?\n([\s\S]*?)\r?\n---/)?.[1] || '';
      const raw = fmText.match(/^\s+version:\s*(.+?)\s*$/m);
      if (raw && !/^["']/.test(raw[1])) {
        warn(`${name}: metadata.version 建议加引号，明确写成字符串`);
        warns++;
      }
      const clPath = path.join(dir, 'CHANGELOG.md');
      const cl = readIf(clPath);
      if (cl === null) {
        bad(`${name}: 缺 CHANGELOG.md（首条版本必须等于 ${version}）`);
        errs++;
      } else {
        const entries = changelogEntries(cl);
        if (!entries.length) {
          bad(`${name}: CHANGELOG.md 没有 \`## [x.y.z]\` 版本小节`);
          errs++;
        } else {
          if (entries[0].version !== version) {
            bad(`${name}: CHANGELOG 首条 ${entries[0].version} ≠ metadata.version ${version}`);
            errs++;
          }
          const seen = new Set();
          for (const e of entries) {
            if (!isSemver(e.version)) {
              bad(`${name}: CHANGELOG 版本 "${e.version}" 不是合法 SemVer`);
              errs++;
            }
            if (seen.has(e.version)) {
              bad(`${name}: CHANGELOG 版本 ${e.version} 重复`);
              errs++;
            }
            seen.add(e.version);
          }

          if (tags !== null) {
            const canonical = tagFor(name, version);
            const tagRe = new RegExp(`^${escapeRe(name)}/v${SEMVER_SRC}$`);
            const mine = tags.filter(
              (t) =>
                t === name ||
                t.startsWith(`${name}/`) ||
                t.startsWith(`${name}-`) ||
                t.startsWith(`${name}@`) ||
                t.startsWith(`${name}_`)
            );
            for (const t of mine) {
              if (!tagRe.test(t)) {
                bad(`${name}: tag "${t}" 不符合 <skill>/v<semver>，应为 ${canonical}`);
                errs++;
                continue;
              }
              const tagged = t.slice(name.length + 2);
              if (!entries.some((e) => e.version === tagged)) {
                warn(`${name}: tag ${t} 的版本不在 CHANGELOG.md 里`);
                warns++;
              }
            }
            if (tags.includes(canonical)) {
              if (/未发布/.test(entries[0].date)) {
                warn(`${name}: 已有 tag ${canonical}，但 CHANGELOG 首条仍标「未发布」`);
                warns++;
              }
            } else {
              if (/^\d{4}-\d{2}-\d{2}$/.test(entries[0].date)) {
                warn(
                  `${name}: CHANGELOG 首条写了发布日期 ${entries[0].date}，但还没有 tag ${canonical}；未发布版本不写日期`
                );
                warns++;
              }
              if (opts.release) {
                bad(`${name}: --release 要求当前版本已打 tag ${canonical}`);
                errs++;
              }
            }
          }
        }
      }
    }
  }

  head(errs ? `失败：${errs} 个错误，${warns} 个警告` : `通过：0 个错误，${warns} 个警告`);
  return errs ? 1 : 0;
}

// ------------------------------------------------------------------ list
function list(root) {
  head(`list · ${root}`);
  for (const name of skillDirs(root)) {
    const text = readIf(path.join(root, name, 'SKILL.md')) || '';
    const fm = parseFrontmatter(text) || {};
    const lines = text.replace(/\n+$/, '').split(/\r?\n/).length;
    const version = fm.metadata?.version || '(无版本)';
    info(
      `${name.padEnd(20)} ${String(lines).padStart(4)} 行  ${version.padEnd(10)} ${(fm.description || '(无描述)').slice(0, 60)}`
    );
  }
  return 0;
}

// ------------------------------------------------------------------ version
function showVersion(root, only) {
  head(`version · ${root}`);
  const dirs = skillDirs(root);
  if (only && !dirs.includes(only)) {
    bad(`没有技能目录 ${only}`);
    return 1;
  }
  const tags = repoTags(root);
  for (const name of only ? [only] : dirs) {
    const text = readIf(path.join(root, name, 'SKILL.md')) || '';
    const fm = parseFrontmatter(text) || {};
    const version = fm.metadata?.version;
    const entries = changelogEntries(readIf(path.join(root, name, 'CHANGELOG.md')) || '');
    const top = entries[0] ? `${entries[0].version}${entries[0].date ? ` · ${entries[0].date}` : ''}` : '(无 CHANGELOG)';
    const tag = version ? tagFor(name, version) : null;
    const has = tag && tags ? tags.includes(tag) : false;
    info(
      `${name}: ${version || '(无版本)'} · CHANGELOG 首条 ${top} · ${
        has ? `已打 tag ${tag}` : `未打 tag${tag ? `（${tag}）` : ''}`
      }`
    );
    if (tag && !has) info(`  打 tag（人工执行）：git tag -a ${tag} -m "${name} v${version}"`);
  }
  return 0;
}

// ------------------------------------------------------------------ bump
function bump(root, name, part, opts) {
  head(`bump · ${name} · ${part}`);
  const dir = path.join(root, name);
  if (!fs.existsSync(path.join(dir, 'SKILL.md'))) {
    bad(`没有技能 ${name}`);
    return 1;
  }
  const text = readIf(path.join(dir, 'SKILL.md')) || '';
  const fm = parseFrontmatter(text);
  const cur = fm?.metadata?.version;
  if (!isSemver(cur)) {
    bad(`当前版本 "${cur || '(缺)'}" 不是合法 SemVer；先运行 init 或手工修正`);
    return 1;
  }
  const m = cur.match(SEMVER_RE);
  let major = Number(m[1]);
  let minor = Number(m[2]);
  let patch = Number(m[3]);
  if (part === 'major') {
    major++;
    minor = 0;
    patch = 0;
  } else if (part === 'minor') {
    minor++;
    patch = 0;
  } else if (part === 'patch') {
    patch++;
  } else {
    bad('版本段必须是 major / minor / patch');
    return 2;
  }
  const next = `${major}.${minor}.${patch}`;
  if (next === cur) {
    bad(`新版本仍是 ${cur}（预发布版本请手工处理）`);
    return 1;
  }
  const clPath = path.join(dir, 'CHANGELOG.md');
  const cl = readIf(clPath);
  if (cl === null) {
    bad('缺 CHANGELOG.md；先运行 init');
    return 1;
  }
  if (changelogEntries(cl).some((e) => e.version === next)) {
    bad(`CHANGELOG 里已有版本 ${next}`);
    return 1;
  }

  info(`${cur} → ${next}`);
  if (opts.dryRun) {
    info('dry-run：未写文件');
    return 0;
  }
  const nextSkill = setMetadataVersion(text, next);
  if (!nextSkill) {
    bad('SKILL.md 缺 frontmatter');
    return 1;
  }
  fs.writeFileSync(path.join(dir, 'SKILL.md'), nextSkill, 'utf8');
  fs.writeFileSync(clPath, prependChangelog(cl, next, opts.note), 'utf8');
  ok(`已写 metadata.version = "${next}" 与 CHANGELOG 首条`);
  const tag = tagFor(name, next);
  info('确认无误后再人工打 tag（本脚本不建 tag、不提交、不推送）：');
  info(`  git tag -a ${tag} -m "${name} v${next}"`);
  return 0;
}

// ------------------------------------------------------------------ entry
function main(argv) {
  const cmd = argv[2];
  const allowed = {
    new: ['--desc', '--force', '--dry-run'],
    check: ['--release'],
    list: [],
    version: [],
    bump: ['--note', '--dry-run'],
    init: ['--version', '--dry-run'],
  };
  const takesValue = { '--desc': true, '--note': true, '--version': true };
  const flags = new Set();
  const pos = [];
  for (let i = 3; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      if (!(allowed[cmd] || []).includes(a)) {
        bad(`未知参数：${a}`);
        return 2;
      }
      flags.add(a);
      if (takesValue[a]) {
        if (!argv[i + 1] || argv[i + 1].startsWith('--')) {
          bad(`${a} 缺少值`);
          return 2;
        }
        i++;
      }
      continue;
    }
    pos.push(a);
  }
  const val = (n) => {
    const i = argv.indexOf(n);
    return i !== -1 ? argv[i + 1] : null;
  };
  const root = path.resolve(pos[0] || '.');

  switch (cmd) {
    case 'new':
      if (!pos[1]) {
        bad('缺少技能名：new <仓库> <name> --desc "..."');
        return 2;
      }
      return newSkill(root, pos[1], {
        desc: val('--desc'),
        force: flags.has('--force'),
        dryRun: flags.has('--dry-run'),
      });
    case 'check':
      return check(root, { release: flags.has('--release') });
    case 'list':
      return list(root);
    case 'version':
      return showVersion(root, pos[1] || null);
    case 'bump':
      if (!pos[1] || !pos[2]) {
        bad('用法：bump <仓库> <skill> <major|minor|patch> [--note "..."]');
        return 2;
      }
      return bump(root, pos[1], pos[2], { note: val('--note'), dryRun: flags.has('--dry-run') });
    case 'init':
      return initVersions(root, pos.slice(1), {
        version: val('--version') || DEFAULT_BASELINE,
        dryRun: flags.has('--dry-run'),
      });
    default:
      console.log(`skill-author

用法：
  node new-skill.mjs new     <仓库目录> <name> --desc "作用 + 何时用" [--force] [--dry-run]
  node new-skill.mjs check   <仓库目录> [--release]
  node new-skill.mjs list    <仓库目录>
  node new-skill.mjs version <仓库目录> [<skill>]
  node new-skill.mjs bump    <仓库目录> <skill> <major|minor|patch> [--note "变更说明"] [--dry-run]
  node new-skill.mjs init    <仓库目录> [<skill>...] [--version 0.1.0] [--dry-run]

约定：一个目录一个技能；目录名 == frontmatter name；仓库根不放 SKILL.md；
技能目录自包含；README 技能表登记一行；SKILL.md ≤ 200 行。
版本：metadata.version 用字符串 SemVer；每个技能有 CHANGELOG.md；Git tag 为 <skill>/v<version>。
本脚本只读写工作树，不建 tag、不提交、不推送。`);
      return cmd ? 2 : 0;
  }
}

process.exit(main(process.argv));
