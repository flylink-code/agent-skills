#!/usr/bin/env node
// Static validator for hw-debug-host single-file offline HTML prototypes.
// Zero external dependencies; safe to run from any working directory.

import fs from 'node:fs';
import path from 'node:path';

function usage() {
  console.log('Usage: node check-prototype.mjs <prototype.html>');
}

const args = process.argv.slice(2);
if (args.length !== 1 || args[0] === '-h' || args[0] === '--help') {
  usage();
  process.exit(args.length === 1 ? 0 : 2);
}

const target = path.resolve(args[0]);
if (!fs.existsSync(target) || !fs.statSync(target).isFile()) {
  console.error(`[ERROR] File not found: ${target}`);
  process.exit(2);
}

const html = fs.readFileSync(target, 'utf8');
const errors = [];
const warnings = [];

// 1. Offline purity check (no external CDN scripts, stylesheets, or font imports)
const externalRefs = [];
const extRe = /(?:src|href)\s*=\s*["'](https?:\/\/[^"']+)["']|@import\s+url\(\s*["']?(https?:\/\/[^"')]+)["']?\s*\)/gi;
for (const m of html.matchAll(extRe)) {
  const url = m[1] || m[2];
  // Allow standard XML namespaces like http://www.w3.org/2000/svg
  if (/^https?:\/\/www\.w3\.org\//i.test(url)) continue;
  externalRefs.push(url);
}
if (externalRefs.length) {
  errors.push(`发现外网资源引用（必须纯离线）：${externalRefs.join(', ')}`);
}

// 2. Inline <script> syntax check using Function constructor
const scripts = [...html.matchAll(/<script(?:\s+[^>]*)?>([\s\S]*?)<\/script>/gi)];
if (!scripts.length) {
  warnings.push('未发现内联 <script> 交互逻辑');
} else {
  scripts.forEach((m, idx) => {
    const code = m[1].trim();
    if (!code) return;
    try {
      new Function(code);
    } catch (err) {
      errors.push(`第 ${idx + 1} 段 <script> 存在语法错误：${err.message}`);
    }
  });
}

// 3. Hardware topology SVG & interactive hook checks
const hasSvg = /<svg[\s>]/i.test(html);
if (!hasSvg) {
  errors.push('缺少硬件拓扑 <svg> 主视图');
}
const hasBlockHooks = /data-sel\s*=/.test(html);
const hasSwitchHooks = /data-sw(?:bit)?\s*=/.test(html);
if (!hasBlockHooks) {
  warnings.push('未检测到硬件功能块选中挂钩（建议为可点击块添加 data-sel 属性）');
}
if (!hasSwitchHooks) {
  warnings.push('未检测到图上可直操开关挂钩（建议为开关元素添加 data-sw 或 data-swbit 属性）');
}

// 4. Layout trap check: html,body { height: 100vh / 100%; overflow: hidden } breaks inline previews
const styleBlocks = [...html.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/gi)].map(m => m[1]).join('\n');
if (/html\s*,\s*body\s*\{[^}]*height\s*:\s*100(?:vh|%)/i.test(styleBlocks)) {
  warnings.push('检测到 html, body 设置了 height: 100%/100vh，在内嵌预览容器下可能导致高度循环或裁切');
}
if (/body\s*\{[^}]*overflow\s*:\s*hidden/i.test(styleBlocks)) {
  warnings.push('检测到 body 设置了 overflow: hidden，窄屏下可能裁切内容');
}

// 5. Interlock / protection / responsive sanity hints
if (!/tabular-nums/i.test(styleBlocks)) {
  warnings.push('建议在根样式开启 font-variant-numeric: tabular-nums 防止遥测数值刷新抖动');
}
if (!/@media\s*\(/i.test(styleBlocks)) {
  warnings.push('未检测到响应式 @media 规则，窄屏体验可能受限');
}
if (!/toast|互锁|互斥|锁存/i.test(html)) {
  warnings.push('未检测到互锁/互斥或反馈提示文案，请确认是否已按 references/interlock-checklist.md 核对');
}

console.log(`check-prototype · ${path.basename(target)}`);
console.log(`  文件大小: ${(Buffer.byteLength(html, 'utf8') / 1024).toFixed(1)} KiB`);
console.log(`  内联脚本: ${scripts.length} 段`);
if (errors.length) {
  console.log('\n错误:');
  for (const e of errors) console.log(`  ✖ ${e}`);
}
if (warnings.length) {
  console.log('\n警告:');
  for (const w of warnings) console.log(`  ! ${w}`);
}
if (!errors.length && !warnings.length) {
  console.log('  ✔ 全部静态检查通过（0 错误，0 警告）');
}

process.exit(errors.length ? 1 : 0);
