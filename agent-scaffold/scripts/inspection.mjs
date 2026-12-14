import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';

const containers = /^(projects|modules|examples?|tests?|packages|services|libs|apps|components|submodules|workspaces)$/i;
const skip = /^(\.git|agent|node_modules|\.venv|venv|build|dist|target|__pycache__|\.cache|out|coverage|vendor|third[_-]?party|generated|cmake-build-.*)$/i;
const build = /^(package.json|pyproject.toml|CMakeLists.txt|Makefile|Cargo.toml|go.mod|platformio.ini|.*\.(uvprojx|ioc|xpr|qpf|kicad_pro|PrjPcb|sln))$/i;
const placeholder = /（(?:填写[^）]*|待填|一句话|提交或版本、[^）]*|可重复执行的命令[^）]*|通过 \/ 失败 \/ 未执行[^）]*|写当前优先事项[^）]*)）|【待填】|<工程名>|<实际路径>/;
const has = (dir, rel) => fs.existsSync(path.join(dir, rel));
const read = (dir, rel) => has(dir, rel) ? fs.readFileSync(path.join(dir, rel), 'utf8') : '';

function lines(text) {
  let fence = '';
  return text.split(/\r?\n/).map(line => {
    const marker = line.match(/^\s*(`{3,}|~{3,})/)?.[1];
    if (marker) {
      if (!fence) fence = marker;
      else if (marker.startsWith(fence)) fence = '';
      return '';
    }
    return fence || /^\s*(?:>|示例[：:]|例如[：:])/.test(line) ? '' : line;
  });
}

export function contentChecks(dir, warn, info, verbose) {
  const cards = ['requirements', 'software', 'hardware', 'plan'].map(name => `agent/context/${name}.md`);
  let requiredMap = false;
  for (const file of ['AGENTS.md', 'agent/index.md', ...cards]) {
    const body = lines(read(dir, file));
    body.forEach((line, i) => {
      const token = line.match(placeholder)?.[0];
      const field = line.split('|')[1]?.trim() || token;
      if (token) warn(`${file}:${i + 1} 尚未填写 · ${field}`);
      if (line.includes('doc/CODE_MAP_INDEX.md') && !/可选|现有导航或/.test(line)) requiredMap = true;
      if (verbose && /^updated:/.test(line)) info(`${file} ${line}`);
      for (const match of line.matchAll(/`(?:(?:node|python3?|bash|sh|pwsh) )?((?:\.\/)?(?:scripts\/)?[\w./-]+\.(?:m?js|py|sh|ps1|bat|cmd))`/g)) {
        if (!has(dir, match[1])) warn(`${file}:${i + 1} 脚本路径不存在：${match[1]}`);
      }
    });
    if (verbose && file.endsWith('/plan.md')) {
      const evidence = body.join('\n').match(/## 最近一次验证\s+([\s\S]*?)(?=\n## |$)/)?.[1];
      if (evidence) info(`最近一次验证 · ${evidence.trim()}`);
    }
  }
  return requiredMap;
}

function git(dir, ...args) {
  const result = spawnSync('git', ['--no-optional-locks', '-C', dir, ...args], { encoding: 'utf8', windowsHide: true });
  return result.status === 0 ? result.stdout.trimEnd() : '';
}

function local(dir, rel) {
  if (!rel || path.isAbsolute(rel) || /^[a-z]+:/i.test(rel)) return false;
  let current = dir;
  for (const part of rel.split(/[\\/]/)) {
    if (part === '..' || skip.test(part)) return false;
    current = path.join(current, part);
    if (fs.lstatSync(current, { throwIfNoEntry: false })?.isSymbolicLink()) return false;
  }
  return true;
}

function routes(dir) {
  const refs = new Set();
  for (const line of lines(read(dir, 'agent/index.md'))) {
    for (const match of line.matchAll(/`([^`]+)`|\[[^\]]*\]\(([^)]+)\)/g)) {
      let ref = (match[1] || match[2]).split('#')[0].replaceAll('\\', '/');
      if (match[2]) ref = ref.replace(/^\.\.\//, '');
      if (/[<>（*?]/.test(ref) || !local(dir, ref)) continue;
      ref = path.posix.normalize(ref).replace(/\/$/, '');
      if (/^(projects|modules|examples?|tests?|packages|services|libs|apps|components|submodules|workspaces)\//i.test(ref) || /\/(AGENTS|README)\.md$/i.test(ref)) refs.add(ref);
    }
  }
  return refs;
}

export function classify(dir, mode) {
  const names = fs.readdirSync(dir).filter(n => !/^\.|^(agent|AGENTS.md|CLAUDE.md|LICENSE)$/i.test(n));
  if (mode === 'workspace' || (has(dir, 'projects') && !has(dir, 'agent/.manifest.json'))) return 'workspace · 聚合工作区';
  if (names.some(n => /\.(kicad_pro|PrjPcb|SchDoc)$/i.test(n))) return '硬件 · project';
  if (names.some(n => /\.(xpr|qpf|vhd|sv|v)$/i.test(n))) return 'FPGA · project';
  if (names.some(n => /\.(ioc|uvprojx)$/i.test(n))) return '固件 · project';
  if (names.length && names.every(n => !build.test(n) && /^(docs?|images|assets|.*\.(md|rst|pdf|docx?|drawio|txt))$/i.test(n))) return '文档仓 · 沿用文档索引';
  if (!names.length) return '骨架 · 暂缓';
  const parent = path.basename(path.dirname(dir));
  if (/^(tests?|examples?)$/i.test(parent)) return '测试或示例 · 按需接入';
  if (/^(libs|modules)$/i.test(parent)) return '公共库 · project';
  if (parent === 'services' || names.includes('Dockerfile')) return '服务 · project';
  return '工程 · project';
}

export function inventory(dir) {
  const refs = routes(dir);
  const children = new Set();
  const pending = new Set();
  const pins = new Map();
  if (has(dir, '.gitmodules')) {
    const config = git(dir, 'config', '-z', '-f', '.gitmodules', '--get-regexp', '^submodule\\..*\\.path$');
    for (const record of config.split('\0').filter(Boolean)) {
      const rel = record.slice(record.indexOf('\n') + 1);
      if (!local(dir, rel)) continue;
      if (has(dir, `${rel}/.git`)) children.add(rel);
      else pending.add(rel);
    }
    if (has(dir, '.git')) {
      for (const row of git(dir, 'ls-files', '--stage', '-z').split('\0')) {
        const match = row.match(/^160000 ([\da-f]+) 0\t(.+)$/);
        if (match) pins.set(match[2], match[1]);
      }
    }
  }
  const unavailable = ref => [...pending].some(p => ref === p || ref.startsWith(`${p}/`));
  for (const ref of refs) {
    if (unavailable(ref)) continue;
    const rel = /\.md$/i.test(ref) ? path.posix.dirname(ref) : ref;
    if (rel !== '.' && fs.statSync(path.join(dir, rel), { throwIfNoEntry: false })?.isDirectory()) children.add(rel);
  }
  function scan(base) {
    for (const entry of fs.readdirSync(path.join(dir, base), { withFileTypes: true })) {
      if (!entry.isDirectory() || skip.test(entry.name)) continue;
      const rel = path.posix.join(base, entry.name);
      if (unavailable(rel) || children.has(rel)) continue;
      const full = path.join(dir, rel);
      if (['.git', '.gitmodules', 'AGENTS.md', 'agent/.manifest.json', 'agent/index.md'].some(f => has(full, f))) children.add(rel);
      else if (containers.test(entry.name)) scan(rel);
      else if (base === 'projects' || fs.readdirSync(full).some(f => build.test(f))) children.add(rel);
    }
  }
  scan('');
  const direct = [...children].sort().filter(rel => ![...children].some(other => rel.startsWith(`${other}/`)));
  return { refs, direct, pending, pins, unavailable };
}

export function checkRoutes(dir, data, warn, bad) {
  for (const ref of data.refs) {
    if (data.unavailable(ref)) continue;
    const stat = fs.statSync(path.join(dir, ref), { throwIfNoEntry: false });
    if (!stat || (/\.md$/i.test(ref) && !stat.isFile())) bad(`agent/index.md 工程断链：${ref}`);
  }
  for (const rel of data.direct) {
    const entries = [...data.refs].filter(ref => ref.startsWith(`${rel}/`));
    if (!entries.length) warn(`父级索引缺少工程入口：${rel}`);
    else if (has(dir, `${rel}/AGENTS.md`) && !entries.includes(`${rel}/AGENTS.md`)) warn(`复核入口：${rel}/AGENTS.md 已存在`);
  }
}

export function repository(dir) {
  if (!has(dir, '.git')) return {};
  const remote = git(dir, 'remote', 'get-url', 'origin').replace(/^(?:\w+:\/\/)?(?:[^/]+@)?([^/:]+)[:/]/, '$1/').replace(/\.git\/?$/, '');
  const head = git(dir, 'rev-parse', '--verify', 'HEAD');
  const dirty = git(dir, 'status', '--porcelain', '--ignore-submodules=none');
  const recent = git(dir, 'log', '-1', '--format=%cs %s');
  return { remote, head, detail: `HEAD ${head || '未知'} · ${dirty ? '有本地修改' : '无本地修改'} · ${recent}` };
}
