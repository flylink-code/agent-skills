#!/usr/bin/env node
/**
 * agent-scaffold · 路由式 agent 知识体系安装器（v2）
 *
 *   node scaffold.mjs detect    <目录> [--recursive] [--verbose]
 *   node scaffold.mjs init      <目录> [--mode project|workspace] [--name 名称] [--claude-bridge] [--force] [--dry-run]
 *   node scaffold.mjs adopt     <目录> [--mode project|workspace] [--name 名称] [--claude-bridge] [--force] [--dry-run]
 *   node scaffold.mjs extend    <目录> --title "..." [--body "..."] [--slug x] [--dry-run]
 *   node scaffold.mjs verify    <目录> [--recursive] [--verbose]
 *   node scaffold.mjs upgrade   <目录> --check [--recursive] [--verbose]
 *   node scaffold.mjs uninstall <目录> [--dry-run]
 *
 * 纯 Node，无依赖。adopt 对既有 AGENTS.md 只做 marker 区块注入，区块外零改动。
 * 旧工程整理与重构见同目录 migrate.mjs（audit / plan / apply）。
 */
import { classify, inventory, checkRoutes, contentChecks, repository } from './inspection.mjs';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const TEMPLATES = path.resolve(HERE, '..', 'templates');
const KIT_VERSION = '2.1.0';
const SKILL_VERSION = (() => {
  try {
    const text = fs.readFileSync(path.resolve(HERE, '..', 'SKILL.md'), 'utf8');
    const frontmatter = text.match(/^---\r?\n([\s\S]*?)\r?\n---/)?.[1] || '';
    const metadata = frontmatter.match(/^metadata:\s*\r?\n((?:[ \t]+.*\r?\n?)*)/m)?.[1] || '';
    return metadata.match(/^\s+version:\s*["']?([^"'\s]+)["']?/m)?.[1] || 'unknown';
  } catch {
    return 'unknown';
  }
})();

const BEGIN = '<!-- agent-kit:begin -->';
const END = '<!-- agent-kit:end -->';
const MANIFEST = path.join('agent', '.manifest.json');

const RULES = ['00-global', '10-code', '15-audience', '20-git', '30-docs', '40-debug', '50-research', '60-archive', '70-isolation'];
const PLAYBOOKS = ['10-create', '20-implement', '30-debug', '40-optimize', '50-archive'];
const CONTEXT = ['requirements', 'hardware', 'software', 'plan', 'decisions'];
/** 只有这三张是「事实源摘要卡」；plan / decisions 是日志 */
const FACT_CARDS = ['requirements', 'hardware', 'software'];

const SHARED = [
  ...RULES.map((n) => ({ dest: `agent/rules/${n}.md`, tpl: `rules/${n}.md` })),
  ...PLAYBOOKS.map((n) => ({ dest: `agent/playbooks/${n}.md`, tpl: `playbooks/${n}.md` })),
  ...CONTEXT.map((n) => ({ dest: `agent/context/${n}.md`, tpl: `context/${n}.md` })),
  { dest: 'agent/context/research/RESEARCH_INDEX.md', tpl: 'context/research/RESEARCH_INDEX.md' },
  { dest: 'agent/context/archive/ARCHIVE_INDEX.md', tpl: 'context/archive/ARCHIVE_INDEX.md' },
  { dest: 'agent/context/archive/_TEMPLATE.md', tpl: 'context/archive/_TEMPLATE.md' },
];

const MODES = {
  project: { agents: 'AGENTS.template.md', index: 'index.md', files: SHARED },
  workspace: { agents: 'AGENTS.workspace.template.md', index: 'index.workspace.md', files: SHARED },
};

const BUDGET = { 'agent/index.md': 120, AGENTS_MD: 60, DEFAULT: 200 };

// ---------------------------------------------------------------- helpers
const ok = (m) => console.log(`  ✔ ${m}`);
const info = (m) => console.log(`  · ${m}`);
const warn = (m) => console.log(`  ! ${m}`);
const bad = (m) => console.log(`  ✘ ${m}`);
const head = (m) => console.log(`\n${m}`);

const sha256 = (buf) => crypto.createHash('sha256').update(buf).digest('hex');
const lineCount = (t) => (t ? t.replace(/\n+$/, '').split(/\r?\n/).length : 0);

function exists(p) {
  try {
    fs.statSync(p);
    return true;
  } catch {
    return false;
  }
}
function readIf(p) {
  return exists(p) ? fs.readFileSync(p, 'utf8') : null;
}
function backupFile(file, dryRun) {
  let backup = `${file}.bak`;
  for (let i = 1; exists(backup); i++) backup = `${file}.bak.${i}`;
  if (!dryRun) fs.copyFileSync(file, backup, fs.constants.COPYFILE_EXCL);
  return backup;
}
function today() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function parseSemver(value) {
  const match = String(value || '').match(/^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/);
  if (!match) return null;
  return { core: [Number(match[1]), Number(match[2]), Number(match[3])], pre: match[4] ? match[4].split('.') : [] };
}

function compareSemver(a, b) {
  const left = parseSemver(a);
  const right = parseSemver(b);
  if (!left || !right) return null;
  for (let i = 0; i < 3; i++) {
    if (left.core[i] !== right.core[i]) return left.core[i] < right.core[i] ? -1 : 1;
  }
  if (!left.pre.length && !right.pre.length) return 0;
  if (!left.pre.length) return 1;
  if (!right.pre.length) return -1;
  for (let i = 0; i < Math.max(left.pre.length, right.pre.length); i++) {
    const x = left.pre[i];
    const y = right.pre[i];
    if (x === undefined) return -1;
    if (y === undefined) return 1;
    const xn = /^\d+$/.test(x);
    const yn = /^\d+$/.test(y);
    if (xn && yn) {
      if (Number(x) !== Number(y)) return Number(x) < Number(y) ? -1 : 1;
    } else if (xn !== yn) {
      return xn ? -1 : 1;
    } else if (x !== y) {
      return x < y ? -1 : 1;
    }
  }
  return 0;
}

function markerBlock(mode) {
  const ws = mode === 'workspace';
  return [
    BEGIN,
    '',
    '## Agent 主路由（agent-kit）',
    '',
    ws
      ? '在 `agent/index.md` 查工程清单。工程内任务读 `projects/<工程>/AGENTS.md`，默认不读写其他工程。'
      : '按任务从 `agent/index.md` 选读规则、手册和事实卡。',
    '',
    '- 只问问题、要方案或评审时不改文件。行动边界和证据判断见 `agent/rules/00-global.md`。',
    ws
      ? '- 跨工程任务先在索引中确认范围与隔离规则。各工程的接手命令见该工程入口。'
      : '- 接手工程时查 `agent/context/software.md` 的运行与验证命令，读 `agent/context/plan.md` 对齐进度。',
    '',
    '本节由 agent-scaffold 生成与维护；重复执行只替换本节。**本节之外的既有约定优先**，冲突时以项目原有规则为准。',
    END,
  ].join('\n');
}

function render(tpl, name) {
  return tpl
    .replaceAll('{{PROJECT_NAME}}', name)
    .replaceAll('{{DATE}}', today())
    .replaceAll('{{KIT_VERSION}}', KIT_VERSION);
}

function markerRange(text) {
  const start = text.indexOf(BEGIN);
  const end = text.indexOf(END);
  if (start === -1 && end === -1) return { mode: 'absent' };
  if (start < 0 || end < start || text.lastIndexOf(BEGIN) !== start || text.lastIndexOf(END) !== end) {
    return { mode: 'broken' };
  }
  return { mode: 'present', start, after: end + END.length };
}

// Work on bytes: decoding the legacy prefix/suffix can change their encoding.
function replaceMarker(bytes, range, block) {
  const start = range.start ?? bytes.length;
  const after = range.after ?? bytes.length;
  return Buffer.concat([bytes.subarray(0, start), Buffer.from(block), bytes.subarray(after)]);
}

function loadManifest(root) {
  const p = path.join(root, MANIFEST);
  if (!exists(p)) return null;
  try {
    return JSON.parse(fs.readFileSync(p, 'utf8'));
  } catch {
    return null;
  }
}
function saveManifest(root, m) {
  const p = path.join(root, MANIFEST);
  fs.mkdirSync(path.dirname(p), { recursive: true });
  fs.writeFileSync(p, JSON.stringify(m, null, 2) + '\n', 'utf8');
}

/** 在指定 ## 小节的表格末尾追加一行 */
function addRowToSection(text, heading, row) {
  const lines = text.split(/(?<=\n)/);
  /** 标题常带补充说明（「（约束，不是流程）」这类），比对时统一剥掉括号部分，避免措辞微调就找不到小节 */
  const norm = (s) => s.trim().replace(/[（(].*$/, '').trim();
  const h = lines.findIndex((l) => l.trim() === heading || norm(l) === norm(heading));
  if (h === -1) return { ok: false, reason: `找不到小节 ${heading}` };
  let i = h + 1;
  while (i < lines.length && !lines[i].trim().startsWith('|')) {
    if (/^#{2,3}\s/.test(lines[i])) return { ok: false, reason: `${heading} 下没有表格` };
    i++;
  }
  if (i >= lines.length) return { ok: false, reason: `${heading} 下没有表格` };
  let j = i;
  while (j < lines.length && lines[j].trim().startsWith('|')) j++;
  const lastRow = lines[j - 1];
  const newline = lastRow.match(/\r?\n$/)?.[0] ?? text.match(/\r?\n/)?.[0] ?? '\n';
  lines.splice(j, 0, lastRow.endsWith('\n') ? row + newline : newline + row);
  return { ok: true, text: lines.join('') };
}

function detectMode(root) {
  const m = loadManifest(root);
  if (m?.mode) return m.mode;
  return exists(path.join(root, 'projects')) && exists(path.join(root, 'doc')) ? 'workspace' : 'project';
}

// ---------------------------------------------------------------- commands
function reportChanges(root, manifest, output) {
  const files = Object.entries(manifest.files || {});
  const changed = files.filter(([rel, hash]) => {
    const file = path.join(root, rel);
    return exists(file) && sha256(fs.readFileSync(file)) !== hash;
  });
  if (changed.length) output(`${changed.length} 个受管文件已由工程定制，卸载时保留`);
  else if (files.every(([rel]) => exists(path.join(root, rel)))) output(`manifest 一致 · ${files.length} 个受管文件`);
}

function detect(root, verbose) {
  head(`detect · ${root}`);
  if (!exists(root)) {
    bad(`目录不存在：${root}`);
    return 1;
  }
  const agentsPath = path.join(root, 'AGENTS.md');
  const agents = readIf(agentsPath);
  const m = loadManifest(root);
  const marker = markerRange(agents ?? '').mode;
  const hasMarker = marker === 'present';
  const cmap = path.join(root, 'doc', 'CODE_MAP_INDEX.md');
  const projects = exists(path.join(root, 'projects'))
    ? fs.readdirSync(path.join(root, 'projects'), { withFileTypes: true }).filter((e) => e.isDirectory()).map((e) => e.name)
    : [];

  info(`AGENTS.md        ${agents !== null ? `存在 · ${lineCount(agents)} 行` : '不存在'}`);
  info(`kit marker       ${hasMarker ? '已注入' : marker === 'broken' ? '异常' : '无'}`);
  info(`agent/ 目录      ${exists(path.join(root, 'agent')) ? '存在' : '不存在'}`);
  info(`manifest         ${m ? `skill ${m.skillVersion || '未记录'} · kit ${m.kitVersion || '未记录'} · ${m.mode || 'project'} · ${Object.keys(m.files || {}).length} 个受管文件` : '无'}`);
  info(`代码地图         ${exists(cmap) ? 'doc/CODE_MAP_INDEX.md 已生成' : '未生成'}`);
  if (projects.length) info(`子工程           ${projects.join(', ')}`);
  if (exists(path.join(root, 'doc'))) info(`doc/ 共享资料    存在`);

  const kind = classify(root, detectMode(root));
  info(`类型建议 · ${kind}`);
  if (verbose) info(repository(root).detail || '无独立 Git 记录');
  head('建议');
  if (agents === null) {
    info(`按工程类型决定接入范围 · ${kind}`);
  } else if (m?.agentsMdMode === 'created') {
    ok('已接入 → verify 检查现有路由与受管文件');
  } else if (hasMarker) {
    ok('已接入 → adopt 可安全重复执行（只替换 marker 区块）');
  } else if (agents.includes(BEGIN) || agents.includes(END)) {
    warn('marker 残缺 → 先人工修好，再 adopt（脚本不猜边界）');
  } else {
    ok('旧工程 → 先 audit 盘点，按需 adopt');
    info('   node <skill>/scripts/migrate.mjs audit <目录>');
  }
  if (m) reportChanges(root, m, info);
  return 0;
}

function install(root, { mode, name, claudeBridge, force, dryRun }) {
  head(`${mode} · ${root}${dryRun ? ' （dry-run，不落盘）' : ''}`);
  if (!exists(TEMPLATES)) {
    bad(`模板目录缺失：${TEMPLATES}`);
    return 1;
  }
  const spec = MODES[mode];
  if (!spec) {
    bad(`未知模式：${mode}（project | workspace）`);
    return 1;
  }
  if (!exists(root)) {
    if (dryRun) info(`将创建目录 ${root}`);
    else fs.mkdirSync(root, { recursive: true });
  }

  const projName = name || path.basename(path.resolve(root));
  const manifest = loadManifest(root) || {
    kitVersion: KIT_VERSION,
    skillVersion: SKILL_VERSION,
    mode,
    projectName: projName,
    createdAt: today(),
    agentsMdMode: null,
    files: {},
    templateHashes: {},
  };
  manifest.kitVersion = KIT_VERSION;
  manifest.skillVersion = SKILL_VERSION;
  manifest.mode = mode;
  manifest.projectName = manifest.projectName || projName;

  const plan = [{ src: spec.agents, dest: 'AGENTS.md', special: 'agents' }, { src: spec.index, dest: 'agent/index.md' }, ...spec.files];
  let writes = 0;
  let skips = 0;

  for (const f of plan) {
    const destAbs = path.join(root, f.dest);
    const tplAbs = path.join(TEMPLATES, f.src || f.tpl);
    if (!exists(tplAbs)) {
      bad(`模板缺失：${f.src || f.tpl}`);
      continue;
    }
    const tplBytes = fs.readFileSync(tplAbs);
    const tpl = tplBytes.toString('utf8');
    const tplHash = sha256(tplBytes);
    const markTemplate = (dest) => {
      if (!manifest.templateHashes || typeof manifest.templateHashes !== 'object') manifest.templateHashes = {};
      manifest.templateHashes[dest] = tplHash;
    };

    if (f.special === 'agents') {
      const bytes = exists(destAbs) ? fs.readFileSync(destAbs) : null;
      const cur = bytes?.toString('utf8') ?? null;
      const trackedHash = manifest.files[f.dest];
      const createdByUs = manifest.agentsMdMode === 'created';
      /** 上次由本工具创建、且至今没被手改：内容就是模板，不该再叠一层 marker 区块 */
      const untouchedTemplate = createdByUs && cur !== null && !!trackedHash && sha256(Buffer.from(cur)) === trackedHash;

      if (cur === null) {
        const body = render(tpl, projName);
        if (!dryRun) {
          fs.mkdirSync(path.dirname(destAbs), { recursive: true });
          fs.writeFileSync(destAbs, body, 'utf8');
        }
        manifest.agentsMdMode = 'created';
        manifest.files[f.dest] = sha256(Buffer.from(body));
        markTemplate(f.dest);
        ok(`创建 ${f.dest}（${lineCount(body)} 行）`);
        writes++;
      } else if (createdByUs) {
        /** 本工具创建的模板文件：绝不再叠 marker（会与既有路由重复）；--force 时备份后按模板刷新 */
        if (!force) {
          info(`${f.dest} 由本工具创建${untouchedTemplate ? '且未手改' : '后被手改'}，跳过（要按当前模板刷新用 --force，会先备份 .bak）`);
          manifest.agentsMdMode = 'created';
          skips++;
          continue;
        }
        const bak = backupFile(destAbs, dryRun);
        warn(`已备份 → ${path.relative(root, bak)}`);
        const body = render(tpl, projName);
        if (!dryRun) fs.writeFileSync(destAbs, body, 'utf8');
        manifest.agentsMdMode = 'created';
        manifest.files[f.dest] = sha256(Buffer.from(body));
        markTemplate(f.dest);
        ok(`按模板刷新 ${f.dest}（${lineCount(cur)} → ${lineCount(body)} 行）`);
        writes++;
      } else {
        const range = markerRange(bytes);
        if (range.mode === 'broken') {
          bad(`${f.dest} 的 marker 残缺、重复或顺序错误，请人工修正后重跑`);
          return 1;
        }
        const updated = replaceMarker(bytes, range, markerBlock(mode));
        if (updated.equals(bytes)) {
          info(`${f.dest} 已是最新，未改`);
          manifest.agentsMdMode = 'marker';
          skips++;
          continue;
        }
        if (!dryRun) fs.writeFileSync(destAbs, updated);
        manifest.agentsMdMode = 'marker';
        delete manifest.files[f.dest];
        ok(`${range.mode === 'absent' ? '注入' : '替换'} marker 区块 · ${f.dest}（区块外零改动）`);
        writes++;
      }
      continue;
    }

    const cur = readIf(destAbs);
    if (cur !== null && !force) {
      info(`已存在，跳过 · ${f.dest}`);
      skips++;
      continue;
    }
    if (cur !== null && force) {
      const bak = backupFile(destAbs, dryRun);
      warn(`已备份 → ${path.relative(root, bak)}`);
    }
    const body = render(tpl, projName);
    if (!dryRun) {
      fs.mkdirSync(path.dirname(destAbs), { recursive: true });
      fs.writeFileSync(destAbs, body, 'utf8');
    }
    manifest.files[f.dest] = sha256(Buffer.from(body));
    markTemplate(f.dest);
    ok(`${cur === null ? '创建' : '覆盖'} ${f.dest}（${lineCount(body)} 行）`);
    writes++;
  }

  if (claudeBridge) {
    const claudeAbs = path.join(root, 'CLAUDE.md');
    const bridgeBody = '@AGENTS.md\n';
    const cur = readIf(claudeAbs);
    if (cur === bridgeBody) {
      info('CLAUDE.md 已是 @AGENTS.md 桥接，未改');
      if (!manifest.files['CLAUDE.md']) manifest.files['CLAUDE.md'] = sha256(Buffer.from(bridgeBody));
      skips++;
    } else if (cur !== null && !force) {
      warn('CLAUDE.md 已存在且非默认桥接，跳过（需要覆盖请加 --force，会先备份 .bak）');
      skips++;
    } else {
      if (cur !== null && force) {
        const bak = backupFile(claudeAbs, dryRun);
        warn(`已备份 → ${path.relative(root, bak)}`);
      }
      if (!dryRun) fs.writeFileSync(claudeAbs, bridgeBody, 'utf8');
      manifest.files['CLAUDE.md'] = sha256(Buffer.from(bridgeBody));
      ok(`${cur === null ? '创建' : '覆盖'} CLAUDE.md（@AGENTS.md 桥接）`);
      writes++;
    }
  }

  if (!dryRun) saveManifest(root, manifest);
  head(`完成：写入 ${writes}，跳过 ${skips}`);
  if (writes && !dryRun) {
    if (mode === 'workspace') {
      info('下一步：核对直接下级工程的职责、入口与接入范围');
      info('然后填 agent/index.md 的工程表与 agent/context/requirements.md');
    } else {
      info('下一步：据 README、CI 和脚本补齐 AGENTS.md 的工作目录、构建、最小验证和边界，旧工程可引用已有说明');
    }
    info('填写适用事实卡与 plan.md，记录验证结果和未覆盖项，再跑 verify 复核入口、路由与结构');
  }
  return 0;
}

function extend(root, { title, body, slug, dryRun }) {
  head(`extend · ${root}${dryRun ? ' （dry-run）' : ''}`);
  if (!title) {
    bad('缺少 --title（要加的规则/功能一句话）');
    return 2;
  }
  const rulesDir = path.join(root, 'agent', 'rules');
  if (!exists(rulesDir)) {
    bad('未检测到 agent/rules，先跑 init 或 adopt');
    return 1;
  }

  const existing = fs.readdirSync(rulesDir).filter((f) => /^\d{2,}-.+\.md$/.test(f));
  const nums = existing.map((f) => parseInt(f, 10));
  const next = String((nums.length ? Math.max(...nums) : 0) + 10).padStart(2, '0');
  const autoSlug = (slug || title)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 40);
  if (!autoSlug) {
    warn('标题里没有 ASCII 词，文件名退回 rule；建议下次加 --slug log-timestamp');
  }
  const fileName = `${next}-${autoSlug || 'rule'}.md`;
  const rel = `agent/rules/${fileName}`;
  const abs = path.join(root, 'agent', 'rules', fileName);

  const content = `---
status: active
updated: ${today()}
title: ${title}
source: 用户需求（extend）
---

# ${title}

## 规则

${body || '（待补充：具体约束、判定标准）'}

## 为什么

- （要解决的问题 / 不加会出什么事）

## 反模式

- ❌ 

## 适用范围

- 哪些工程 / 阶段适用；不适用时写明例外。
`;
  if (exists(abs)) {
    bad(`目标已存在：${rel}`);
    return 1;
  }
  const indexPath = path.join(root, 'agent', 'index.md');
  const decPath = path.join(root, 'agent', 'context', 'decisions.md');
  const dec = readIf(decPath);
  const mf = loadManifest(root);
  const index = readIf(indexPath) || '';
  const row = addRowToSection(index, '## 规则（约束）', `| ${title} | \`${rel}\` |`);
  if (!row.ok) {
    bad(`agent/index.md 无法登记规则：${row.reason}。请修复索引后重试。`);
    return 1;
  }
  if (dec === null || !mf?.files) {
    bad('缺少决策记录或有效 manifest，请修复后重试');
    return 1;
  }

  const entry = `### ${today()} · 新增规则「${title}」

- **决定**：把「${title}」固化为 \`${rel}\`
- **上下文**：${body || '用户要求'}
- **为什么**：写在临时口头约定里，下个会话即丢失
- **放弃的方案 / 代价**：不落文件、只靠对话提醒
- **后果**：所有读取 agent/rules 的会话都受这条约束
- **可逆性**：可逆（删文件 + 撤销 index 行）
- **成文位置**：定稿后搬进 \`docs/adr/NNNN-<slug>.md\`，这里留一行
- **状态**：active
`;
  const merged = dec + (dec.endsWith('\n') ? '\n' : '\n\n') + entry;
  if (!dryRun) {
    fs.writeFileSync(abs, content, { flag: 'wx', encoding: 'utf8' });
    fs.writeFileSync(indexPath, row.text, 'utf8');
    fs.writeFileSync(decPath, merged, 'utf8');
    mf.files[rel] = sha256(content);
    // 仅推进原本干净的受管文件哈希，让 uninstall 保留既有文件与用户编辑。
    if (mf.files['agent/index.md'] === sha256(index)) mf.files['agent/index.md'] = sha256(row.text);
    if (mf.files['agent/context/decisions.md'] === sha256(dec)) mf.files['agent/context/decisions.md'] = sha256(merged);
    saveManifest(root, mf);
  }
  ok(`新增 ${rel}，同步 agent/index.md、agent/context/decisions.md 与 manifest`);

  head('下一步');
  info(`补全 ${rel} 的「规则」与「反模式」两段`);
  info('跑 verify 确认预算');
  return 0;
}

function verify(root, data, verbose, output) {
  const { ok, info, warn, bad } = output;
  const m = loadManifest(root);

  const agents = readIf(path.join(root, 'AGENTS.md'));
  if (agents === null) {
    bad('AGENTS.md 缺失');
  } else {
    const range = markerRange(agents);
    if (range.mode === 'broken') {
      bad('marker 残缺、重复或顺序错误');
    } else if (range.mode === 'absent') {
      if (m?.agentsMdMode === 'created') ok(`AGENTS.md ${lineCount(agents)} 行（本工具创建，无需 marker）`);
      else if (m?.agentsMdMode === 'marker') {
        bad('manifest 记录的 marker 区块缺失');
      } else {
        warn('未注入 marker 区块（adopt 未执行？）');
      }
    } else {
      ok(`marker 成对 · AGENTS.md ${lineCount(agents)} 行`);
    }
    /** 旧版 init 会把模板再叠一层 marker，这里兜底识别 */
    if (range.mode === 'present' && /每次会话先做三件事/.test(agents)) {
      warn('AGENTS.md 既有完整路由模板又叠加了 marker 区块（疑似重复生成）：两份保留一份即可');
    }
    if (m && m.agentsMdMode === 'created' && lineCount(agents) > BUDGET.AGENTS_MD) {
      warn(`AGENTS.md ${lineCount(agents)} 行 > ${BUDGET.AGENTS_MD} 行路由预算：把细条目移进 agent/index.md`);
    }
  }

  const mode = detectMode(root);
  if (!Object.hasOwn(MODES, mode) || (!m && exists(path.join(root, MANIFEST)))) {
    bad('manifest 内容或模式无效');
    return;
  }
  const spec = MODES[mode];
  const plan = [{ src: spec.index, dest: 'agent/index.md' }, ...spec.files];
  for (const f of plan) {
    const abs = path.join(root, f.dest);
    const text = readIf(abs);
    if (text === null) {
      bad(`缺失 ${f.dest}`);
      continue;
    }
    const n = lineCount(text);
    const cap = BUDGET[f.dest] || BUDGET.DEFAULT;
    if (n > cap) {
      bad(`${f.dest} ${n} 行 > ${cap} 行预算`);
    }
    if (FACT_CARDS.some((c) => f.dest === `agent/context/${c}.md`)) {
      if (!text.includes('## 事实源')) {
        bad(`${f.dest} 缺少「## 事实源」段`);
      } else {
        const src = text.split('## 事实源')[1].split('##')[0];
        const refs = [...src.matchAll(/`([^`]+)`/g)].map((match) => match[1].trim());
        if (!refs.length && !/^\s*(?:-\s*)?(?:不适用[。:：， ]+\S+|.*无独立(?:硬件|软件)依赖)/m.test(src)) {
          bad(`${f.dest} 的「事实源」没有可点击路径`);
        } else {
          for (const ref of refs) {
            if (/[（()<>?*]|^https?:\/\//i.test(ref) || (!ref.includes('/') && !ref.includes('.'))) continue;
            if (!exists(path.join(root, ref))) {
              warn(`${f.dest} 的事实源路径不存在：${ref}`);
            }
          }
        }
      }
    }
    if (CONTEXT.some((c) => f.dest === `agent/context/${c}.md`)) {
      if (!/^---\r?\n[\s\S]*?status:/.test(text)) {
        warn(`${f.dest} 缺 status frontmatter（归档判定会退化）`);
      }
    }
  }

  // 检查所有扩展规则与手册（含 extend 新增）是否超预算
  const checkedDest = new Set(plan.map((f) => f.dest));
  for (const sub of ['agent/rules', 'agent/playbooks']) {
    const dir = path.join(root, sub);
    if (!exists(dir)) continue;
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      if (!entry.isFile() || !entry.name.endsWith('.md')) continue;
      const rel = `${sub}/${entry.name}`;
      if (checkedDest.has(rel)) continue;
      const n = lineCount(readIf(path.join(root, rel)) || '');
      if (n > BUDGET.DEFAULT) {
        bad(`${rel} ${n} 行 > ${BUDGET.DEFAULT} 行预算`);
      }
    }
  }

  // 校验 agent/index.md 中指向 agent/ 内的路径是否存在（防路由断链）
  const indexText = readIf(path.join(root, 'agent/index.md'));
  if (indexText) {
    const seenRefs = new Set();
    for (const match of indexText.matchAll(/`(agent\/[^`]+)`/g)) {
      const ref = match[1].trim();
      if (seenRefs.has(ref) || /[*<>（()]/.test(ref)) continue;
      seenRefs.add(ref);
      if (!exists(path.join(root, ref))) {
        bad(`agent/index.md 存在断链：${ref}`);
      }
    }
  }

  // 熵控：检查 agent/context/** 中活跃/已解决结论是否已过 valid_until
  const now = today();
  const walkContext = (dir) => {
    if (!exists(dir)) return;
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const abs = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        walkContext(abs);
        continue;
      }
      if (!entry.isFile() || !entry.name.endsWith('.md') || entry.name === '_TEMPLATE.md') continue;
      const text = readIf(abs) || '';
      const fm = text.match(/^---\r?\n([\s\S]*?)\r?\n---/);
      if (!fm) continue;
      const statusMatch = fm[1].match(/^status:\s*([a-z]+)/m);
      const validMatch = fm[1].match(/^valid_until:\s*(\d{4}-\d{2}-\d{2})/m);
      const status = statusMatch?.[1] || 'active';
      if (validMatch && ['active', 'resolved'].includes(status) && validMatch[1] < now) {
        warn(`${path.relative(root, abs).replaceAll('\\', '/')} 已过 valid_until（${validMatch[1]}），请复核或归档`);
      }
    }
  };
  walkContext(path.join(root, 'agent', 'context'));

  const arch = readIf(path.join(root, 'agent/context/archive/ARCHIVE_INDEX.md'));
  if (arch !== null && !arch.includes('| 主题')) {
    warn('ARCHIVE_INDEX.md 没有表格，防重做检索会失效');
  }
  const pb = path.join(root, 'agent/playbooks');
  if (!exists(pb)) {
    bad('缺 agent/playbooks/（阶段流程）');
  }

  if (!m) {
    warn('无 manifest：无法校验归因与回滚');
  } else reportChanges(root, m, info);

  checkRoutes(root, data, warn, bad);
  const requiredMap = contentChecks(root, warn, info, verbose);
  if (exists(path.join(root, 'doc/CODE_MAP_INDEX.md'))) ok('代码地图已就位');
  else if (requiredMap) warn('明确引用的代码地图缺失：doc/CODE_MAP_INDEX.md');
  else if (classify(root, detectMode(root)).includes('project')) info('可选代码地图未生成');
}

function upgradeCheck(root, verbose, output) {
  const { ok, info, warn, bad } = output;
  const manifestPath = path.join(root, MANIFEST);
  const manifest = loadManifest(root);
  if (exists(manifestPath) && !manifest) {
    bad('manifest 无法解析，无法检查技能版本与模板基线');
    return;
  }
  if (!manifest) {
    warn('无 manifest，无法检查技能版本与模板基线');
    return;
  }

  const installedSkill = manifest.skillVersion;
  const installedKit = manifest.kitVersion;
  const comparison = installedSkill ? compareSemver(installedSkill, SKILL_VERSION) : null;
  if (!installedSkill) {
    warn(`manifest 缺技能版本（仅有 kitVersion ${installedKit || '未记录'}；kitVersion 是生成体系版本，不等于技能版本）`);
  } else if (comparison === null) {
    warn(`manifest 技能版本不可比较：${installedSkill}（本地 ${SKILL_VERSION}）`);
  } else if (comparison < 0) {
    warn(`技能可升级 · ${installedSkill} → ${SKILL_VERSION}（生成体系 ${installedKit || '未记录'} → ${KIT_VERSION}）`);
  } else if (comparison > 0) {
    warn(`工程由更新版技能接入 · ${installedSkill} > 本地 ${SKILL_VERSION}，请先更新本地技能`);
  } else {
    info(`技能版本一致 · ${SKILL_VERSION}`);
  }
  if (comparison !== 0 && installedKit && installedKit !== KIT_VERSION) {
    info(`生成体系版本 ${installedKit} → ${KIT_VERSION}`);
  }

  const mode = detectMode(root);
  const spec = MODES[mode];
  if (!spec) {
    bad(`未知模式：${mode}`);
    return;
  }

  let markerOutdated = false;
  if (manifest.agentsMdMode !== 'created') {
    const agents = readIf(path.join(root, 'AGENTS.md')) || '';
    const range = markerRange(agents);
    if (range.mode === 'present') {
      if (agents.slice(range.start, range.after).replaceAll('\r\n', '\n') === markerBlock(mode)) info('AGENTS.md marker 区块与当前版本一致');
      else {
        markerOutdated = true;
        warn('AGENTS.md marker 区块有更新 · 执行 adopt 可安全替换（区块外不改）');
      }
    }
  }

  const baseline = manifest.templateHashes && typeof manifest.templateHashes === 'object' && Object.keys(manifest.templateHashes).length
    ? manifest.templateHashes
    : null;
  if (!baseline) {
    warn('manifest 缺模板基线 templateHashes，无法判断模板变化；人工核对后可用当前版本 init/adopt 或 --force 重建基线');
    return;
  }

  const plan = [{ src: spec.agents, dest: 'AGENTS.md' }, { src: spec.index, dest: 'agent/index.md' }, ...spec.files];
  let templateChanges = 0;
  let safe = 0;
  let merge = 0;
  let missing = 0;

  for (const f of plan) {
    if (f.dest === 'AGENTS.md' && manifest.agentsMdMode !== 'created') continue;
    const tplRel = f.src || f.tpl;
    const tplAbs = path.join(TEMPLATES, tplRel);
    if (!exists(tplAbs)) {
      warn(`模板缺失：${tplRel}`);
      continue;
    }
    const currentTemplateHash = sha256(fs.readFileSync(tplAbs));
    const installedTemplateHash = baseline[f.dest];
    const abs = path.join(root, f.dest);

    if (!installedTemplateHash) {
      if (!exists(abs)) {
        warn(`模板新增且工程缺文件 · ${f.dest}（adopt 可补建）`);
        missing++;
      } else if (verbose) {
        info(`模板无历史基线 · ${f.dest}`);
      }
      continue;
    }
    if (installedTemplateHash === currentTemplateHash) {
      if (verbose) info(`模板未变 · ${f.dest}`);
      continue;
    }

    templateChanges++;
    if (!exists(abs)) {
      warn(`模板已更新且工程缺文件 · ${f.dest}（adopt 可补建）`);
      missing++;
      continue;
    }
    const trackedHash = manifest.files?.[f.dest];
    const currentFileHash = sha256(fs.readFileSync(abs));
    if (trackedHash && trackedHash === currentFileHash) {
      warn(`模板已更新，工程文件未改 · ${f.dest}（可安全更新，--force 会先备份）`);
      safe++;
    } else {
      warn(`模板已更新，工程已定制 · ${f.dest}（需人工合并）`);
      merge++;
    }
  }

  if (templateChanges || missing) info(`模板变化 ${templateChanges} · 可安全更新 ${safe} · 需人工合并 ${merge} · 缺失 ${missing}`);
  else info('模板与接入时基线一致');
  if (comparison === 0 && installedKit === KIT_VERSION && !templateChanges && !missing && !markerOutdated) {
    ok(`已是最新 · skill ${SKILL_VERSION} · kit ${KIT_VERSION}`);
  }
}

function uninstall(root, { dryRun }) {
  head(`uninstall · ${root}${dryRun ? ' （dry-run）' : ''}`);
  const m = loadManifest(root);
  if (!m) {
    bad('无 manifest，拒绝卸载（无法判断哪些是本工具创建的文件）');
    return 1;
  }
  const agentsPath = path.join(root, 'AGENTS.md');
  const agents = m.agentsMdMode === 'marker' && exists(agentsPath) ? fs.readFileSync(agentsPath) : null;
  const range = agents && markerRange(agents);
  if (range?.mode === 'broken') {
    bad('marker 残缺、重复或顺序错误，请人工修正后再卸载');
    return 1;
  }
  let removed = 0;
  let kept = 0;

  for (const [rel, h] of Object.entries(m.files || {})) {
    const abs = path.join(root, rel);
    if (!exists(abs)) {
      info(`已不存在 · ${rel}`);
      continue;
    }
    if (sha256(fs.readFileSync(abs)) !== h) {
      warn(`被手工改过，保留 · ${rel}`);
      kept++;
      continue;
    }
    if (!dryRun) fs.rmSync(abs);
    ok(`删除 ${rel}`);
    removed++;
  }

  if (range?.mode === 'present') {
    if (!dryRun) fs.writeFileSync(agentsPath, replaceMarker(agents, range, ''));
    ok('剥离 marker 区块 · AGENTS.md');
    removed++;
  }

  if (!dryRun) {
    fs.rmSync(path.join(root, MANIFEST), { force: true });
    for (const d of [
      'agent/context/archive',
      'agent/context/research',
      'agent/context',
      'agent/playbooks',
      'agent/rules',
      'agent',
    ]) {
      const abs = path.join(root, d);
      if (exists(abs) && fs.readdirSync(abs).length === 0) fs.rmdirSync(abs);
    }
  }

  head(`完成：删除 ${removed}，保留 ${kept}`);
  if (kept) info('保留的文件含手工改动，需你自行决定是否删除');
  return 0;
}

// ---------------------------------------------------------------- entry
function inspect(root, cmd, recursive, verbose) {
  if (!fs.statSync(root, { throwIfNoEntry: false })?.isDirectory()) {
    bad(`目录不存在：${root}`);
    return 1;
  }
  if (!recursive && cmd === 'detect') return detect(root, verbose);
  const counts = { 已接入: 0, 未接入: 0, 文档仓: 0, 骨架: 0, 未初始化: 0, 内容待补充: 0, 错误: 0, 警告: 0 };
  const remotes = new Map();
  const seen = new Set();
  function visit(dir, pin) {
    const real = fs.realpathSync(dir);
    if (seen.has(real)) return;
    seen.add(real);
    const rel = path.relative(root, dir).replaceAll('\\', '/') || '.';
    const kind = classify(dir, detectMode(dir));
    const managed = exists(path.join(dir, MANIFEST)) || exists(path.join(dir, 'agent/index.md')) || markerRange(readIf(path.join(dir, 'AGENTS.md')) || '').mode !== 'absent';
    const category = managed ? '已接入' : kind.startsWith('文档仓') ? '文档仓' : kind.startsWith('骨架') ? '骨架' : '未接入';
    counts[category]++;
    const data = inventory(dir);
    const repo = recursive || verbose ? repository(dir) : {};
    if (repo.remote && repo.head) {
      if (!remotes.has(repo.remote)) remotes.set(repo.remote, []);
      remotes.get(repo.remote).push({ rel, head: repo.head });
    }
    const warnings = [];
    const errors = [];
    const details = [];
    const detail = text => details.push(text);
    const output = { info: detail, ok: detail, warn: text => warnings.push(text), bad: text => errors.push(text) };
    if (cmd === 'verify' && (managed || !recursive)) verify(dir, data, verbose, output);
    if (cmd === 'upgrade' && managed) upgradeCheck(dir, verbose, output);
    if (cmd === 'upgrade' && !managed && !recursive) output.info('未接入，跳过（无 manifest / marker / 路由）');
    if (pin && pin !== repo.head) warnings.push(`子模块版本偏移 · 父仓记录 ${pin} · HEAD ${repo.head || '未知'}`);
    counts.错误 += errors.length;
    counts.警告 += warnings.length;
    if (warnings.some(text => text.includes('尚未填写'))) counts.内容待补充++;
    const status = errors.length ? 'ERROR' : warnings.length ? 'WARN' : (cmd === 'verify' || cmd === 'upgrade') && managed ? 'PASS' : category;
    if (recursive) info(`${rel} · ${status} · ${kind}`);
    else head(`${cmd === 'upgrade' ? 'upgrade --check' : 'verify'} · ${dir}`);
    if (repo.detail) info(`${repo.detail}${pin ? ` · 父仓记录 ${pin}` : ''}`);
    if (verbose || !recursive) details.forEach(info);
    errors.forEach(bad);
    warnings.forEach(warn);
    if (!recursive) head(`${errors.length ? '失败' : cmd === 'upgrade' ? '检查完成' : '通过'}：${errors.length} 个错误，${warnings.length} 个警告`);
    for (const pending of data.pending) {
      info(`子模块未初始化 · ${path.posix.join(rel, pending)}`);
      counts.未初始化++;
    }
    if (recursive) for (const child of data.direct) visit(path.join(dir, child), data.pins.get(child));
  }
  visit(root);
  for (const mounts of remotes.values()) {
    if (mounts.length < 2) continue;
    head(new Set(mounts.map(item => item.head)).size > 1 ? '公共仓库存在不同版本，请复核依赖' : '公共仓库重复挂载');
    for (const mount of mounts) info(`${mount.rel} · ${mount.head}`);
  }
  if (recursive) head(`汇总 · ${Object.entries(counts).map(([key, n]) => `${key} ${n}`).join(' · ')}`);
  return counts.错误 ? 1 : 0;
}

function main(argv) {
  const cmd = argv[2];
  const installFlags = ['--mode', '--name', '--claude-bridge', '--force', '--dry-run'];
  const inspectFlags = ['--recursive', '--verbose'];
  const allowed = new Map([
    ['init', installFlags], ['adopt', installFlags], ['detect', inspectFlags], ['verify', inspectFlags],
    ['upgrade', ['--check', ...inspectFlags]],
    ['extend', ['--title', '--body', '--slug', '--dry-run']], ['uninstall', ['--dry-run']],
  ]);
  const flags = new Map();
  const val = name => flags.get(name);
  let target;
  for (let i = 3; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('-') && !target && arg.trim()) {
      target = arg;
      continue;
    }
    if (!allowed.get(cmd)?.includes(arg) || flags.has(arg)) {
      bad(`${cmd} 不支持或重复的参数：${arg}`);
      return 2;
    }
    if (['--name', '--title', '--body', '--slug', '--mode'].includes(arg)) {
      const value = argv[++i];
      if (!value?.trim() || value.startsWith('--') || (arg === '--mode' && !Object.hasOwn(MODES, value))) {
        bad(`${arg} 缺少有效参数值`);
        return 2;
      }
      flags.set(arg, value);
    } else flags.set(arg, true);
  }
  const root = path.resolve(target || '.');
  const opts = {
    name: val('--name'),
    title: val('--title'),
    body: val('--body'),
    slug: val('--slug'),
    mode: val('--mode') || detectMode(root),
    claudeBridge: flags.has('--claude-bridge'),
    force: flags.has('--force'),
    dryRun: flags.has('--dry-run'),
  };

  switch (cmd) {
    case 'detect':
    case 'verify':
      return inspect(root, cmd, flags.has('--recursive'), flags.has('--verbose'));
    case 'upgrade':
      if (!flags.has('--check')) {
        bad('upgrade 目前只支持 --check（只读检查，不写文件）');
        return 2;
      }
      return inspect(root, 'upgrade', flags.has('--recursive'), flags.has('--verbose'));
    case 'init':
    case 'adopt':
      return install(root, opts);
    case 'extend':
      return extend(root, opts);
    case 'uninstall':
      return uninstall(root, opts);
    default:
      console.log(`agent-scaffold v${SKILL_VERSION}（生成体系 v${KIT_VERSION}）

用法：
  node scaffold.mjs detect    <目录> [--recursive] [--verbose]
  node scaffold.mjs init      <目录> [--mode project|workspace] [--name 名称] [--claude-bridge] [--force] [--dry-run]
  node scaffold.mjs adopt     <目录> [--mode project|workspace] [--name 名称] [--claude-bridge] [--force] [--dry-run]
  node scaffold.mjs extend    <目录> --title "..." [--body "..."] [--slug x] [--dry-run]
  node scaffold.mjs verify    <目录> [--recursive] [--verbose]
  node scaffold.mjs upgrade   <目录> --check [--recursive] [--verbose]
  node scaffold.mjs uninstall <目录> [--dry-run]

  init            新工程：全量生成
  adopt           旧工程：既有 AGENTS.md 只注入 marker 区块，其余零改动
  extend          新建规则分片，在 agent/index.md 登记、记录决策并同步 manifest；根路由保持原样
  upgrade --check 只读对比 manifest 中的技能版本与模板基线，列出可更新项，不写文件
  --recursive     只读逐层检查工程、子模块和父级路由
  --verbose       展开检查详情和版本信息
  --mode          project（默认，单工程）| workspace（doc/ + projects/ 多工程工作区）
  --claude-bridge 生成极简 CLAUDE.md（@AGENTS.md），兼容 Claude Code 与 AGENTS.md 共用真相源
  --force         覆盖 agent/ 下已存在文件（先备份 .bak）
  --dry-run       只报告，不落盘

旧工程整理与重构：node migrate.mjs audit|plan|apply <目录>`);
      return cmd ? 2 : 0;
  }
}

process.exitCode = main(process.argv);
