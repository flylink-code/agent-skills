import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

const scriptPath = fileURLToPath(import.meta.url);
const scriptDir = path.dirname(scriptPath);
const defaultRoot = path.resolve(scriptDir, '..');
const hash = text => createHash('sha256').update(text).digest('hex');
const normalize = text => text.replace(/\r\n/g, '\n');
const compare = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const rel = file => file.split('\\').join('/');

class MissingDependencyError extends Error {
  constructor(specifier) {
    super(`Cannot resolve "${specifier}". Install typescript, web-tree-sitter and tree-sitter-wasms in the workspace, or point CODEMAP_REQUIRE_FROM at a directory whose node_modules provides them.`);
    this.exitCode = 2;
  }
}

// Dependencies are resolved lazily so --help works without parser packages.
// Order: script dir -> project root -> parent -> CODEMAP_REQUIRE_FROM ->
// CODEMAP_SIBLINGS -> ~/.codemap-deps -> legacy sibling installs.
const requireScopes = [];
const addScope = candidate => {
  if (!candidate) return;
  const pkg = candidate.endsWith('.json') ? candidate : path.join(candidate, 'package.json');
  if (!fs.existsSync(pkg)) return;
  try {
    requireScopes.push(createRequire(pkg));
  } catch {
    /* Unreadable package.json; try the next scope. */
  }
};
addScope(scriptDir);
addScope(path.resolve(scriptDir, '..'));
addScope(path.resolve(scriptDir, '..', '..'));
if (process.env.CODEMAP_REQUIRE_FROM) addScope(path.resolve(process.env.CODEMAP_REQUIRE_FROM));
for (const sibling of (process.env.CODEMAP_SIBLINGS || '').split(',').map(s => s.trim()).filter(Boolean)) {
  addScope(path.resolve(sibling));
}
addScope(path.join(os.homedir(), '.codemap-deps'));
// Legacy fallback: two sibling installs that existed on the machine this skill
// grew up on. Harmless elsewhere (missing paths are skipped) and kept so those
// projects keep resolving; new setups should use CODEMAP_SIBLINGS.
for (const legacy of ['Ai-Switcher', 'magpie']) {
  addScope(path.resolve(scriptDir, '..', '..', legacy));
  addScope(path.resolve(scriptDir, '..', legacy));
}
requireScopes.push(createRequire(import.meta.url));

const tryResolvePackage = specifier => {
  for (const scope of requireScopes) {
    try {
      return scope.resolve(specifier);
    } catch {
      /* Not visible from this scope. */
    }
  }
  return '';
};

const resolvePackage = specifier => {
  const found = tryResolvePackage(specifier);
  if (found) return found;
  throw new MissingDependencyError(specifier);
};

let tsCache = null;
function loadTypeScript() {
  if (tsCache) return tsCache;
  for (const scope of requireScopes) {
    try {
      tsCache = scope('typescript');
      return tsCache;
    } catch {
      /* Not visible from this scope. */
    }
  }
  throw new MissingDependencyError('typescript');
}

let treeSitterCache = null;
async function loadTreeSitter() {
  if (!treeSitterCache) {
    treeSitterCache = await import(pathToFileURL(resolvePackage('web-tree-sitter')).href);
  }
  return treeSitterCache;
}

const grammars = new Map();
const rustKinds = new Set([
  'function_item', 'function_signature_item', 'struct_item', 'union_item',
  'enum_item', 'enum_variant', 'trait_item', 'type_item', 'associated_type',
  'const_item', 'static_item', 'mod_item', 'macro_definition', 'field_declaration'
]);
const treeLanguages = {
  '.cs': 'c_sharp', '.go': 'go', '.java': 'java',
  '.c': 'c', '.h': 'cpp', '.cc': 'cpp', '.cpp': 'cpp', '.cxx': 'cpp', '.hpp': 'cpp', '.hh': 'cpp', '.hxx': 'cpp'
};
const treeKinds = new Set([
  'namespace_declaration', 'file_scoped_namespace_declaration', 'namespace_definition',
  'class_declaration', 'struct_declaration', 'interface_declaration', 'record_declaration',
  'enum_declaration', 'enum_member_declaration', 'method_declaration', 'constructor_declaration',
  'property_declaration', 'event_declaration', 'delegate_declaration', 'field_declaration',
  'function_declaration', 'function_definition', 'method_definition', 'type_spec',
  'type_definition', 'alias_declaration', 'union_specifier', 'struct_specifier',
  'enum_specifier', 'class_specifier', 'interface_type', 'const_spec', 'var_spec',
  'enum_constant', 'variable_declarator', 'preproc_def', 'preproc_function_def'
]);
const DECLARATOR_KINDS = new Set([
  'function_definition', 'function_declaration', 'method_definition',
  'type_definition', 'field_declaration', 'declaration'
]);
const LEAF_DECLARATOR_TYPES = new Set([
  'identifier', 'type_identifier', 'field_identifier', 'qualified_identifier', 'destructor_name'
]);
const REFERENCE_KINDS = new Set([
  'function_item', 'struct_item', 'union_item', 'enum_item', 'trait_item', 'type_item',
  'const_item', 'static_item', 'macro_definition', 'mod_item',
  'FunctionDeclaration', 'ClassDeclaration', 'InterfaceDeclaration', 'TypeAliasDeclaration',
  'EnumDeclaration', 'VariableDeclaration', 'ModuleDeclaration',
  'function_definition', 'class_definition',
  'class_declaration', 'interface_declaration', 'enum_declaration', 'record_declaration',
  'function_declaration', 'type_spec', 'declaration',
  'struct_specifier', 'class_specifier', 'enum_specifier', 'type_definition', 'alias_declaration',
  'preproc_def', 'preproc_function_def'
]);
const MODULE_EXTENSIONS = ['.ts', '.tsx', '.mts', '.cts', '.js', '.mjs', '.cjs', '.jsx'];
const C_EXTENSIONS = new Set(['.c', '.h', '.cc', '.cpp', '.cxx', '.hpp', '.hh', '.hxx']);

function unwrapDeclarator(node) {
  let cur = node;
  let hasFunc = false;
  let guard = 0;
  while (cur && guard++ < 16) {
    if (cur.type === 'function_declarator') hasFunc = true;
    if (LEAF_DECLARATOR_TYPES.has(cur.type)) return { node: cur, hasFunc };
    const next = cur.childForFieldName('declarator') ?? (cur.type === 'parenthesized_declarator' ? cur.namedChildren[0] : null);
    if (!next || next === cur) break;
    cur = next;
  }
  return { node: null, hasFunc };
}

const GRAMMAR_PACKAGES = {
  rust: 'tree-sitter-rust',
  python: 'tree-sitter-python',
  c_sharp: 'tree-sitter-c-sharp',
  go: 'tree-sitter-go',
  java: 'tree-sitter-java',
  c: 'tree-sitter-c',
  cpp: 'tree-sitter-cpp'
};

export function resolveGrammarCandidates(language) {
  const fileName = `tree-sitter-${language}.wasm`;
  const candidates = [];
  const addCandidate = file => {
    if (file && !candidates.includes(file)) candidates.push(file);
  };
  if (process.env.CODEMAP_WASM_DIR) {
    const custom = path.join(path.resolve(process.env.CODEMAP_WASM_DIR), fileName);
    if (fs.existsSync(custom)) addCandidate(custom);
  }
  const pkg = GRAMMAR_PACKAGES[language];
  if (pkg) addCandidate(tryResolvePackage(`${pkg}/${fileName}`));
  addCandidate(tryResolvePackage(`@vscode/tree-sitter-wasm/wasm/${fileName}`));
  addCandidate(tryResolvePackage(`tree-sitter-wasms/out/${fileName}`));
  return candidates;
}

let parserInitialized = false;
async function parserFor(language) {
  if (!grammars.has(language)) {
    const { Parser, Language } = await loadTreeSitter();
    if (!parserInitialized) {
      await Parser.init();
      parserInitialized = true;
    }
    const candidates = resolveGrammarCandidates(language);
    if (!candidates.length) {
      throw new MissingDependencyError(`tree-sitter-wasms/out/tree-sitter-${language}.wasm (or @vscode/tree-sitter-wasm / CODEMAP_WASM_DIR)`);
    }
    const parser = new Parser();
    let loaded = false;
    let lastError = null;
    for (const wasmPath of candidates) {
      try {
        parser.setLanguage(await Language.load(wasmPath));
        loaded = true;
        break;
      } catch (error) {
        lastError = error;
        console.error(`Warning: failed to load grammar ${wasmPath} (${error.message}); trying fallback.`);
      }
    }
    if (!loaded) {
      throw new Error(`Unable to load tree-sitter grammar for "${language}" from [${candidates.join(', ')}]: ${lastError?.message || 'unknown error'}`);
    }
    grammars.set(language, parser);
  }
  return grammars.get(language);
}

export async function extract(file, text) {
  const symbols = [];
  const diagnostics = [];
  const astImports = [];
  const add = (name, kind, line, scope = '') => symbols.push({ name, kind, line, scope });

  if (/\.(?:[cm]?[jt]sx?)$/.test(file)) {
    const ts = loadTypeScript();
    const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true);
    const kinds = new Set([
      ts.SyntaxKind.FunctionDeclaration, ts.SyntaxKind.ClassDeclaration,
      ts.SyntaxKind.InterfaceDeclaration, ts.SyntaxKind.TypeAliasDeclaration,
      ts.SyntaxKind.EnumDeclaration, ts.SyntaxKind.EnumMember,
      ts.SyntaxKind.ModuleDeclaration, ts.SyntaxKind.MethodDeclaration,
      ts.SyntaxKind.MethodSignature, ts.SyntaxKind.PropertyDeclaration,
      ts.SyntaxKind.PropertySignature, ts.SyntaxKind.GetAccessor,
      ts.SyntaxKind.SetAccessor, ts.SyntaxKind.VariableDeclaration,
      ts.SyntaxKind.TypeParameter, ts.SyntaxKind.BindingElement
    ]);
    const walk = (node, scope = '') => {
      let next = scope;
      const line = source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1;
      if (ts.isImportDeclaration(node) && ts.isStringLiteral(node.moduleSpecifier)) {
        const specifier = node.moduleSpecifier.text;
        const names = [];
        const clause = node.importClause;
        if (clause) {
          if (clause.name) names.push(clause.name.text);
          if (clause.namedBindings) {
            if (ts.isNamedImports(clause.namedBindings)) {
              for (const el of clause.namedBindings.elements) names.push((el.propertyName ?? el.name).text);
            } else if (ts.isNamespaceImport(clause.namedBindings)) {
              names.push('*');
            }
          }
        } else {
          names.push('*');
        }
        if (names.length) astImports.push({ names: [...new Set(names)], specifier, line });
      } else if (ts.isExportDeclaration(node) && node.moduleSpecifier && ts.isStringLiteral(node.moduleSpecifier)) {
        const specifier = node.moduleSpecifier.text;
        const names = [];
        if (node.exportClause && ts.isNamedExports(node.exportClause)) {
          for (const el of node.exportClause.elements) names.push((el.propertyName ?? el.name).text);
        } else {
          names.push('*');
        }
        if (names.length) astImports.push({ names: [...new Set(names)], specifier, line });
      }
      const namedExpression = ts.isFunctionExpression(node) || ts.isClassExpression(node);
      const callableProperty = ts.isPropertyAssignment(node) && (ts.isArrowFunction(node.initializer) || ts.isFunctionExpression(node.initializer));
      if ((kinds.has(node.kind) || namedExpression || callableProperty) && node.name) {
        const name = node.name.getText(source);
        add(name, ts.SyntaxKind[node.kind], line, scope);
        next = scope ? `${scope}.${name}` : name;
      } else if ((ts.isFunctionDeclaration(node) || ts.isClassDeclaration(node)) && !node.name) {
        add('default', ts.SyntaxKind[node.kind], line, scope);
        next = 'default';
      } else if (ts.isConstructorDeclaration(node)) {
        add('constructor', 'Constructor', line, scope);
      } else if (ts.isExportAssignment(node)) {
        add('default', 'ExportAssignment', line, scope);
      } else if (ts.isExportSpecifier(node)) {
        add(node.name.text, 'ExportSpecifier', line, scope);
      }
      ts.forEachChild(node, child => walk(child, next));
    };
    walk(source);
    diagnostics.push(...source.parseDiagnostics.map(d => `line ${source.getLineAndCharacterOfPosition(d.start ?? 0).line + 1}: ${ts.flattenDiagnosticMessageText(d.messageText, ' ')}`));
  } else if (/\.(rs|py)$/.test(file) || treeLanguages[path.extname(file).toLowerCase()]) {
    const ext = path.extname(file).toLowerCase();
    const language = file.endsWith('.rs') ? 'rust' : file.endsWith('.py') ? 'python' : treeLanguages[ext];
    // This grammar snapshot mistakes Rust inner attributes for shebangs. Treat
    // them as outer attributes for declaration extraction, preserving offsets.
    const input = language === 'rust' ? text.replace(/^(\s*)#!(?=\[)/gm, '$1# ') : text;
    const tree = (await parserFor(language)).parse(input);
    const walk = (node, scope = '', inFunctionBody = false) => {
      let next = scope;
      const line = node.startPosition.row + 1;
      // Language-specific AST import / include extraction
      if ((language === 'c' || language === 'cpp') && node.type === 'preproc_include') {
        const incPath = node.childForFieldName('path');
        if (incPath?.type === 'string_literal') {
          const spec = incPath.text.replace(/^"|"$/g, '').trim();
          if (spec) astImports.push({ kind: 'include', specifier: spec, line });
        }
      } else if (language === 'python' && node.type === 'import_from_statement') {
        const modNode = node.childForFieldName('module_name');
        const moduleName = modNode?.text?.trim() || '';
        const names = [];
        for (const child of node.namedChildren) {
          if (child === modNode) continue;
          if (child.type === 'aliased_import') {
            const orig = child.childForFieldName('name')?.text?.trim();
            if (orig) names.push(orig);
          } else if (child.type === 'dotted_name') {
            names.push(child.text.trim());
          } else if (child.type === 'wildcard_import') {
            names.push('*');
          }
        }
        if (moduleName && names.length) astImports.push({ kind: 'python', module: moduleName, names: [...new Set(names)], line });
      } else if (language === 'python' && node.type === 'import_statement') {
        for (const child of node.namedChildren) {
          const mod = child.type === 'aliased_import' ? child.childForFieldName('name')?.text?.trim() : child.type === 'dotted_name' ? child.text.trim() : '';
          if (mod) astImports.push({ kind: 'python', module: mod, names: ['*'], line });
        }
      } else if (language === 'go' && node.type === 'import_spec') {
        const raw = node.childForFieldName('path')?.text?.replace(/^["`]|["`]$/g, '').trim();
        if (raw) astImports.push({ kind: 'go', specifier: raw, line });
      } else if (language === 'java' && node.type === 'import_declaration') {
        const target = node.namedChildren.find(ch => ch.type === 'scoped_identifier' || ch.type === 'identifier');
        if (target) astImports.push({ kind: 'java', specifier: target.text.trim(), line });
      }

      let name = node.childForFieldName('name');
      let isFuncProto = false;
      if (!name && DECLARATOR_KINDS.has(node.type)) {
        const unwrapped = unwrapDeclarator(node.childForFieldName('declarator'));
        name = unwrapped.node;
        isFuncProto = unwrapped.hasFunc;
      }
      const isTreeLang = Boolean(treeLanguages[ext]);
      const allowDeclaration = node.type === 'declaration' && isTreeLang && isFuncProto && !inFunctionBody;
      const shouldAdd =
        (language === 'rust' && rustKinds.has(node.type)) ||
        (language === 'python' && ['function_definition', 'class_definition'].includes(node.type)) ||
        (isTreeLang && (treeKinds.has(node.type) || allowDeclaration));
      if (shouldAdd && name) {
        add(name.text, node.type, line, scope);
        next = scope ? `${scope}::${name.text}` : name.text;
      }
      if (node.type === 'impl_item') {
        next = [node.childForFieldName('trait')?.text, node.childForFieldName('type')?.text].filter(Boolean).join(' for ');
        add(next, 'impl', line, scope);
      }
      if (node.type === 'macro_invocation') {
        add(node.childForFieldName('macro')?.text ?? 'macro', 'macro invocation (unexpanded)', line, scope);
      }
      if (node.type === 'ERROR' || node.isMissing) diagnostics.push(`line ${line}: ${node.type}`);
      const nextInBody = inFunctionBody || node.type === 'compound_statement';
      for (const child of node.namedChildren) walk(child, next, nextInBody);
    };
    walk(tree.rootNode);
    tree.delete();
  } else {
    // PowerShell/BAT have no bundled grammar: expose only declaration/label navigation.
    for (const [index, line] of text.split('\n').entries()) {
      if (file.endsWith('.ps1')) {
        const match = /^\s*(?:function|filter|class|enum)\s+([\w:-]+)/i.exec(line);
        if (match) add(match[1], 'lexical declaration', index + 1);
      } else if (file.endsWith('.bat') || file.endsWith('.cmd')) {
        const match = /^:([\w-]+)\s*$/.exec(line);
        if (match) add(match[1], 'batch label', index + 1);
      } else {
        const match = /^\s*(?:function\s+([\w:-]+)(?:\s*\(\s*\))?|([\w:-]+)\s*\(\s*\))\s*\{?/.exec(line);
        const name = match?.[1] || match?.[2];
        if (name && !['if', 'for', 'while', 'case', 'select'].includes(name)) {
          add(name, 'shell function', index + 1);
        }
      }
    }
  }
  const imports = file.endsWith('.rs') ? extractImports(file, text) : astImports;
  return { symbols, diagnostics, imports };
}

const RUST_USE_BLOCK = /(?:^|\n)[ \t]*(?:pub(?:\([^)]*\))?\s+)?use\s+([^;]+);/g;
const TS_IMPORT_BLOCK = /^[ \t]*(?:import|export)\s+(?:type\s+)?([\s\S]*?)\s+from\s+['"]([^'"]+)['"]/gm;

// Import-level edges only: what a file asks for, not what a type checker binds.
export function extractImports(file, text) {
  const imports = [];
  if (/\.(?:[cm]?[jt]sx?)$/.test(file)) {
    for (const match of text.matchAll(TS_IMPORT_BLOCK)) {
      const [spec, source] = [match[1], match[2]];
      const names = [];
      const defaultImport = /^([A-Za-z_$][\w$]*)\s*(?:,|$)/.exec(spec);
      if (defaultImport) names.push(defaultImport[1]);
      const braces = /\{([\s\S]*?)\}/.exec(spec);
      if (braces) {
        for (const item of braces[1].split(',')) {
          const name = item.trim().replace(/^type\s+/, '').split(/\s+as\s+/)[0].trim();
          if (/^[A-Za-z_$][\w$]*$/.test(name)) names.push(name);
        }
      }
      if (names.length) imports.push({ names: [...new Set(names)], specifier: source });
    }
  } else if (file.endsWith('.rs')) {
    for (const match of text.matchAll(RUST_USE_BLOCK)) {
      const line = text.slice(0, match.index).split('\n').length + (match[0].startsWith('\n') ? 1 : 0);
      for (const leaf of parseRustUse(match[1])) imports.push({ names: [leaf.name], prefix: leaf.prefix, line });
    }
  }
  return imports;
}

// `use a::b::{C, D as E, self, f::*};` -> [{name:'C', prefix:['a','b']}, {name:'D', prefix:['a','b']},
// {name:'b', prefix:['a']}]. Aliases keep the original name: the edge points at the declaration.
function parseRustUse(body) {
  const leaves = [];
  const stack = [];
  let segments = [];
  let current = '';
  const flush = () => {
    const text = current.trim().replace(/\s+as\s+[\w]+\s*$/, '');
    current = '';
    if (!text) return;
    if (text === 'self') {
      if (segments.length) leaves.push({ name: segments[segments.length - 1], prefix: segments.slice(0, -1) });
      return;
    }
    if (text === '*' || text.endsWith('::*')) return;
    const parts = text.split('::').map(part => part.trim()).filter(Boolean);
    if (!parts.length) return;
    const name = parts[parts.length - 1];
    if (/^[A-Za-z_]\w*$/.test(name)) leaves.push({ name, prefix: [...segments, ...parts.slice(0, -1)] });
  };
  for (const char of body.replace(/\/\/[^\n]*/g, ' ')) {
    if (char === '{') {
      stack.push(segments);
      const pending = current.trim().replace(/::$/, '');
      segments = [...segments, ...(pending ? pending.split('::').map(part => part.trim()).filter(Boolean) : [])];
      current = '';
    } else if (char === '}') {
      flush();
      segments = stack.pop() ?? [];
    } else if (char === ',') {
      flush();
    } else {
      current += char;
    }
  }
  flush();
  return leaves;
}

const moduleRuleCache = new WeakMap();
const moduleRules = config => {
  const cached = moduleRuleCache.get(config);
  if (cached) return cached;
  const rules = Object.entries(config.modules ?? {})
    .map(([pattern, template]) => ({ segments: pattern.split('/').filter(Boolean), template }))
    .sort((a, b) => b.segments.length - a.segments.length || compare(b.template, a.template));
  moduleRuleCache.set(config, rules);
  return rules;
};

export function moduleOf(file, config = {}) {
  const parts = rel(file).split('/');
  for (const rule of moduleRules(config)) {
    // A trailing wildcard routes a directory: it must have a segment after it,
    // otherwise `src/*/` would swallow the files that live directly in `src/`.
    if (rule.segments[rule.segments.length - 1] === '*' && parts.length <= rule.segments.length) continue;
    const captures = [];
    let matched = true;
    for (const [index, segment] of rule.segments.entries()) {
      const actual = parts[index];
      if (actual === undefined) {
        matched = false;
        break;
      }
      if (segment === '*') captures.push(actual);
      else if (segment !== actual) {
        matched = false;
        break;
      }
    }
    if (!matched) continue;
    let captureIndex = 0;
    return rule.template.replace(/\*/g, () => captures[captureIndex++] ?? '');
  }
  return config.defaultModule ?? 'tooling';
}

export function eligible(file, config) {
  const parts = file.split('/');
  if (parts.some(part => (config.excludeSegments ?? []).includes(part))) return false;
  if (Array.isArray(config.excludePatterns) && config.excludePatterns.some(pattern => new RegExp(pattern).test(file))) return false;
  if (!((config.roots ?? []).some(root => file.startsWith(`${root}/`)) || !file.includes('/'))) return false;
  return (config.extensions ?? []).includes(path.extname(file));
}

function gitList(dir) {
  return execFileSync('git', ['ls-files', '-z', '--cached', '--others', '--exclude-standard'], {
    cwd: dir,
    encoding: 'utf8',
    maxBuffer: 32 * 1024 * 1024
  }).split('\0').filter(Boolean);
}

function walkNonGitDir(root, relDir, excludeSegments, out) {
  const absDir = path.join(root, relDir);
  if (!fs.existsSync(absDir)) return;
  for (const entry of fs.readdirSync(absDir, { withFileTypes: true })) {
    if (excludeSegments.includes(entry.name)) continue;
    const relPath = relDir ? `${relDir}/${entry.name}` : entry.name;
    if (entry.isDirectory()) walkNonGitDir(root, relPath, excludeSegments, out);
    else if (entry.isFile()) out.add(relPath);
  }
}

export function inventory(root, config) {
  const discovered = new Set();
  const rootHasGit = fs.existsSync(path.join(root, '.git'));
  if (rootHasGit) {
    for (const file of gitList(root)) discovered.add(file);
  } else {
    for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
      if (entry.isFile()) discovered.add(entry.name);
    }
  }
  for (const sub of config.roots ?? []) {
    const subDir = path.join(root, sub);
    if (fs.existsSync(path.join(subDir, '.git'))) {
      for (const file of gitList(subDir)) discovered.add(`${sub}/${file}`);
    } else if (!rootHasGit && fs.existsSync(subDir)) {
      walkNonGitDir(root, sub, config.excludeSegments ?? [], discovered);
    }
  }
  return [...discovered]
    .filter(file => eligible(file, config))
    .filter(file => fs.existsSync(path.join(root, file)) && fs.lstatSync(path.join(root, file)).isFile())
    .sort(compare);
}

const escape = value => String(value).replaceAll('|', '\\|').replaceAll('`', "'").replace(/\s+/g, ' ');
const link = file => file.split('/').map(encodeURIComponent).join('/');
const posixRel = (fromDir, toPath) => path.posix.relative(fromDir.replace(/\\/g, '/'), toPath.replace(/\\/g, '/'));

function resolveConfigPath(root) {
  if (process.env.CODEMAP_CONFIG) return path.resolve(process.env.CODEMAP_CONFIG);
  const nextToScript = path.join(scriptDir, 'codemap.config.json');
  if (root === defaultRoot) return nextToScript;
  const inRootDoc = path.join(root, 'doc', 'codemap.config.json');
  if (fs.existsSync(inRootDoc)) return inRootDoc;
  throw new Error(`No ${path.join(root, 'doc', 'codemap.config.json')} and ${root} is not the directory above ${path.basename(scriptPath)}.`);
}

function readConfig(root) {
  const configPath = resolveConfigPath(root);
  if (!fs.existsSync(configPath)) {
    throw new Error(`No codemap.config.json at ${configPath}.`);
  }
  const configText = fs.readFileSync(configPath, 'utf8');
  const config = JSON.parse(configText);
  if (!Number.isInteger(config.pageRows) || config.pageRows < 1 || config.pageRows > 150) throw new Error('pageRows must be 1..150');
  for (const [key, fallback] of [['outputDir', 'doc/codemap'], ['indexFile', 'doc/CODE_MAP_INDEX.md'], ['cacheFile', 'doc/.codemap-cache.json']]) {
    const target = path.resolve(root, config[key] || fallback);
    const insideDoc = path.relative(path.resolve(root, 'doc'), target);
    if (!insideDoc || insideDoc === '..' || insideDoc.startsWith(`..${path.sep}`) || path.isAbsolute(insideDoc)) throw new Error(`${key} must be inside the project doc/ directory`);
  }
  return { config, configText };
}

const fingerprint = configText => hash(normalize(fs.readFileSync(scriptPath, 'utf8')) + configText);
const runHint = root => `node ${rel(path.relative(root, scriptPath))}`;

async function collectRecords(root, config, { check, selected, version }) {
  const cacheFileRel = (config.cacheFile || 'doc/.codemap-cache.json').replace(/\\/g, '/');
  const cachePath = path.join(root, ...cacheFileRel.split('/'));
  let cache = {};
  if (!check && fs.existsSync(cachePath)) {
    try {
      const stored = JSON.parse(fs.readFileSync(cachePath, 'utf8'));
      if (stored.version === version) cache = stored.files;
    } catch {
      /* Rebuild invalid local cache. */
    }
  }
  const files = inventory(root, config);
  if (selected && !files.some(file => moduleOf(file, config) === selected) && !Object.keys(cache).some(file => moduleOf(file, config) === selected)) {
    throw new Error(`Unknown module: ${selected}`);
  }
  const records = {};
  let parsed = 0;
  for (const file of files) {
    const text = normalize(fs.readFileSync(path.join(root, file), 'utf8'));
    const digest = hash(text);
    if (cache[file]?.hash === digest) records[file] = cache[file];
    else {
      if (selected && moduleOf(file, config) !== selected) throw new Error(`Changed uncached file outside ${selected}: ${file}; run ${runHint(root)}`);
      records[file] = { hash: digest, ...await extract(file, text) };
      parsed++;
    }
  }
  if (selected && Object.keys(cache).some(file => !records[file] && moduleOf(file, config) !== selected)) {
    throw new Error(`Deletion outside selected module; run ${runHint(root)}`);
  }
  return { files, records, parsed, cachePath, version };
}

function readTsPathAliases(root, config = {}) {
  const candidates = config.tsconfig ? [config.tsconfig] : ['tsconfig.json', 'jsconfig.json'];
  for (const relFile of candidates) {
    const abs = path.resolve(root, relFile);
    if (!fs.existsSync(abs)) continue;
    try {
      const stripped = fs.readFileSync(abs, 'utf8')
        .replace(/\/\*[\s\S]*?\*\//g, '')
        .replace(/(^|[^:\\])\/\/[^\r\n]*/g, '$1')
        .replace(/,\s*([}\]])/g, '$1');
      const parsed = JSON.parse(stripped);
      const opts = parsed?.compilerOptions ?? {};
      const paths = opts.paths && typeof opts.paths === 'object' ? opts.paths : null;
      if (!paths) continue;
      const baseDir = path.posix.normalize(rel(path.relative(root, path.resolve(path.dirname(abs), opts.baseUrl || '.'))));
      const basePrefix = baseDir === '.' || !baseDir ? '' : `${baseDir}/`;
      const rules = [];
      for (const [pattern, targets] of Object.entries(paths)) {
        if (!Array.isArray(targets) || !targets.length) continue;
        const star = pattern.indexOf('*');
        rules.push({
          prefix: star >= 0 ? pattern.slice(0, star) : pattern,
          suffix: star >= 0 ? pattern.slice(star + 1) : '',
          wildcard: star >= 0,
          targets: targets.filter(t => typeof t === 'string').map(t => `${basePrefix}${rel(t).replace(/^\.\//, '')}`)
        });
      }
      rules.sort((a, b) => b.prefix.length - a.prefix.length || compare(a.prefix, b.prefix));
      return rules;
    } catch {
      /* Ignore unreadable or non-JSON tsconfig. */
    }
  }
  return [];
}

function resolveModuleCandidates(base, fileSet) {
  const clean = path.posix.normalize(base);
  const candidates = [clean];
  for (const extension of MODULE_EXTENSIONS) candidates.push(clean + extension);
  for (const extension of MODULE_EXTENSIONS) candidates.push(`${clean}/index${extension}`);
  return candidates.find(candidate => fileSet.has(candidate)) ?? '';
}

function resolveTsAliasImport(specifier, aliases, fileSet) {
  for (const rule of aliases) {
    if (rule.wildcard) {
      if (!specifier.startsWith(rule.prefix) || !specifier.endsWith(rule.suffix)) continue;
      if (specifier.length < rule.prefix.length + rule.suffix.length) continue;
      const captured = specifier.slice(rule.prefix.length, specifier.length - rule.suffix.length);
      for (const target of rule.targets) {
        const hit = resolveModuleCandidates(target.replace('*', captured), fileSet);
        if (hit) return hit;
      }
    } else if (specifier === rule.prefix) {
      for (const target of rule.targets) {
        const hit = resolveModuleCandidates(target, fileSet);
        if (hit) return hit;
      }
    }
  }
  return '';
}

function resolveInclude(importer, specifier, fileSet, files, includeDirs = []) {
  const clean = rel(specifier).replace(/^\.\//, '');
  const dir = path.posix.dirname(importer);
  const local = path.posix.normalize(dir === '.' ? clean : path.posix.join(dir, clean));
  if (fileSet.has(local)) return { status: 'resolved', target: local };
  for (const inc of includeDirs) {
    const candidate = path.posix.normalize(path.posix.join(rel(inc), clean));
    if (fileSet.has(candidate)) return { status: 'resolved', target: candidate };
  }
  const suffix = `/${clean}`;
  const matches = files.filter(candidate => candidate === clean || candidate.endsWith(suffix));
  if (matches.length === 1) return { status: 'resolved', target: matches[0] };
  if (matches.length > 1) return { status: 'ambiguous', target: '' };
  return { status: 'unresolved', target: '' };
}

function resolvePythonModule(importer, moduleSpec, fileSet, roots = []) {
  const match = /^(\.+)(.*)$/.exec(moduleSpec);
  if (match) {
    let baseDir = path.posix.dirname(importer);
    for (let i = 1; i < match[1].length; i++) baseDir = path.posix.dirname(baseDir);
    const tail = match[2] ? match[2].split('.').join('/') : '';
    const joined = baseDir === '.' ? tail : tail ? path.posix.join(baseDir, tail) : baseDir;
    const candidates = tail ? [`${joined}.py`, `${joined}/__init__.py`] : [`${joined}/__init__.py`];
    return candidates.find(candidate => fileSet.has(path.posix.normalize(candidate))) ?? '';
  }
  const relMod = moduleSpec.split('.').join('/');
  const prefixes = ['', ...roots.map(r => `${rel(r).replace(/\/+$/, '')}/`)];
  const hits = new Set();
  for (const prefix of prefixes) {
    for (const candidate of [`${prefix}${relMod}.py`, `${prefix}${relMod}/__init__.py`]) {
      const normalized = path.posix.normalize(candidate);
      if (fileSet.has(normalized)) hits.add(normalized);
    }
  }
  return hits.size === 1 ? [...hits][0] : '';
}

export function buildReferenceGraph(files, records, options = {}) {
  const declarations = new Map();
  const rustDeclarations = new Map();
  const goPackageDirs = new Map();
  for (const file of files) {
    const local = new Map();
    const crate = rustCrateOf(file);
    const modulePath = crate ? rustModulePath(file) : null;
    if (file.endsWith('.go')) {
      const dir = path.posix.dirname(file);
      const list = goPackageDirs.get(dir) ?? [];
      list.push(file);
      goPackageDirs.set(dir, list);
    }
    for (const symbol of records[file].symbols) {
      if (symbol.scope !== '' || !REFERENCE_KINDS.has(symbol.kind)) continue;
      if (!local.has(symbol.name)) local.set(symbol.name, symbol);
      if (crate && modulePath) {
        const key = `${crate}\u0000${symbol.name}`;
        const entries = rustDeclarations.get(key) ?? [];
        entries.push({ file, line: symbol.line, path: modulePath.join('::') });
        rustDeclarations.set(key, entries);
      }
    }
    declarations.set(file, local);
  }
  const aliases = options.tsAliases ?? (options.root ? readTsPathAliases(options.root, options.config) : []);
  const includeDirs = options.config?.includeDirs ?? [];
  const roots = options.config?.roots ?? [];
  const incoming = new Map();
  const symbolRefs = new Map();
  const fileEdges = new Map();
  const fileIncoming = new Map();
  let resolved = 0;
  let unresolved = 0;
  let ambiguous = 0;
  const fileSet = new Set(files);
  const recordFileEdge = (from, to, line, specifier) => {
    if (!to || from === to) return;
    let out = fileEdges.get(from);
    if (!out) {
      out = new Set();
      fileEdges.set(from, out);
    }
    out.add(to);
    let inc = fileIncoming.get(to);
    if (!inc) {
      inc = [];
      fileIncoming.set(to, inc);
    }
    if (!inc.some(item => item.from === from && item.line === (line ?? 0) && item.specifier === specifier)) {
      inc.push({ from, line: line ?? 0, specifier });
    }
  };
  const bumpDeclaration = (from, toFile, toLine, name, importLine, specifier) => {
    const key = `${toFile}\u0000${toLine}\u0000${name}`;
    incoming.set(key, (incoming.get(key) ?? 0) + 1);
    const list = symbolRefs.get(key) ?? [];
    list.push({ from, line: importLine ?? 0, specifier: specifier || name });
    symbolRefs.set(key, list);
    recordFileEdge(from, toFile, importLine, specifier || name);
    resolved++;
  };
  for (const file of files) {
    for (const entry of records[file].imports ?? []) {
      if (Array.isArray(entry.prefix)) {
        for (const name of entry.names) {
          const anchor = rustAnchorPath(file, entry.prefix);
          const candidates = anchor ? (rustDeclarations.get(`${rustCrateOf(file)}\u0000${name}`) ?? []) : [];
          const pool = candidates.filter(site => site.path === anchor.join('::'));
          if (!pool.length) unresolved++;
          else if (pool.length > 1) ambiguous++;
          else bumpDeclaration(file, pool[0].file, pool[0].line, name, entry.line, [...entry.prefix, name].join('::'));
        }
      } else if (entry.kind === 'include') {
        const hit = resolveInclude(file, entry.specifier, fileSet, files, includeDirs);
        if (hit.status === 'resolved') {
          recordFileEdge(file, hit.target, entry.line, entry.specifier);
          resolved++;
        } else if (hit.status === 'ambiguous') {
          ambiguous++;
        } else {
          unresolved++;
        }
      } else if (entry.kind === 'python') {
        const target = resolvePythonModule(file, entry.module, fileSet, roots);
        if (!target) {
          unresolved += entry.names.length;
          continue;
        }
        for (const name of entry.names) {
          if (name === '*') {
            recordFileEdge(file, target, entry.line, entry.module);
            resolved++;
            continue;
          }
          const declaration = declarations.get(target)?.get(name);
          if (declaration) bumpDeclaration(file, target, declaration.line, name, entry.line, `${entry.module}.${name}`);
          else {
            const subTarget = resolvePythonModule(file, `${entry.module}.${name}`, fileSet, roots);
            if (subTarget) {
              recordFileEdge(file, subTarget, entry.line, `${entry.module}.${name}`);
              resolved++;
            } else {
              unresolved++;
            }
          }
        }
      } else if (entry.kind === 'go') {
        const spec = rel(entry.specifier).replace(/\/+$/, '');
        const matchingDirs = [...goPackageDirs.keys()].filter(dir => dir === spec || dir.endsWith(`/${spec}`));
        if (matchingDirs.length === 1) {
          const target = goPackageDirs.get(matchingDirs[0]).slice().sort(compare)[0];
          recordFileEdge(file, target, entry.line, entry.specifier);
          resolved++;
        } else if (matchingDirs.length > 1) {
          ambiguous++;
        } else {
          unresolved++;
        }
      } else if (entry.kind === 'java') {
        const parts = entry.specifier.split('.');
        const name = parts[parts.length - 1];
        const suffix = `${parts.join('/')}.java`;
        const matches = files.filter(candidate => candidate === suffix || candidate.endsWith(`/${suffix}`));
        if (matches.length === 1) {
          const declaration = declarations.get(matches[0])?.get(name);
          if (declaration) bumpDeclaration(file, matches[0], declaration.line, name, entry.line, entry.specifier);
          else {
            recordFileEdge(file, matches[0], entry.line, entry.specifier);
            resolved++;
          }
        } else if (matches.length > 1) {
          ambiguous++;
        } else {
          unresolved++;
        }
      } else if (typeof entry.specifier === 'string') {
        const target = entry.specifier.startsWith('.')
          ? resolveRelativeImport(file, entry.specifier, fileSet)
          : resolveTsAliasImport(entry.specifier, aliases, fileSet);
        for (const name of entry.names) {
          if (name === '*') {
            if (target) {
              recordFileEdge(file, target, entry.line, entry.specifier);
              resolved++;
            } else {
              unresolved++;
            }
            continue;
          }
          const declaration = target ? declarations.get(target)?.get(name) : undefined;
          if (declaration) bumpDeclaration(file, target, declaration.line, name, entry.line, entry.specifier);
          else unresolved++;
        }
      } else {
        unresolved += entry.names?.length ?? 1;
      }
    }
  }
  return { declarations, incoming, symbolRefs, fileEdges, fileIncoming, stats: { resolved, unresolved, ambiguous } };
}

// Rust 2018 paths: `crate`/`self`/`super` anchor a path to a module directory; a bare
// leading segment is an external crate and stays unresolved rather than guessed.
function rustAnchorPath(importer, prefix) {
  const selfPath = rustModulePath(importer);
  if (!selfPath) return null;
  let anchor = null;
  for (const segment of prefix) {
    if (segment === 'crate') {
      anchor = [];
    } else if (segment === 'self') {
      anchor = [...selfPath];
    } else if (segment === 'super') {
      anchor = (anchor ?? selfPath).slice(0, -1);
    } else if (anchor === null) {
      return null;
    } else {
      anchor.push(segment);
    }
  }
  return anchor ?? selfPath;
}

function rustCrateOf(file) {
  if (!file.endsWith('.rs')) return '';
  const parts = file.split('/');
  const index = parts.lastIndexOf('src');
  return index >= 0 ? parts.slice(0, index).join('/') || '.' : '';
}

function rustModulePath(file) {
  const parts = file.split('/');
  const index = parts.lastIndexOf('src');
  if (index < 0 || index >= parts.length - 1) return null;
  const inner = parts.slice(index + 1);
  const base = inner[inner.length - 1].replace(/\.rs$/, '');
  const dirs = inner.slice(0, -1);
  return ['mod', 'lib', 'main'].includes(base) ? dirs : [...dirs, base];
}

function resolveRelativeImport(importer, specifier, fileSet) {
  const base = path.posix.normalize(path.posix.join(path.posix.dirname(importer), specifier));
  return resolveModuleCandidates(base, fileSet);
}

const hubRows = graph => {
  const rows = [];
  for (const [file, local] of graph.declarations) {
    for (const [name, symbol] of local) {
      const count = graph.incoming.get(`${file}\u0000${symbol.line}\u0000${name}`) ?? 0;
      if (count > 0) rows.push({ file, name, kind: symbol.kind, line: symbol.line, count });
    }
  }
  return rows.sort((a, b) => b.count - a.count || compare(a.name, b.name) || compare(a.file, b.file));
};

const fileHubRows = graph => {
  const rows = [];
  for (const [file, refs] of graph.fileIncoming ?? []) {
    const uniqueImporters = new Set(refs.map(item => item.from));
    if (uniqueImporters.size > 0) rows.push({ file, count: uniqueImporters.size });
  }
  return rows.sort((a, b) => b.count - a.count || compare(a.file, b.file));
};

export function findReferences(graph, files, query, limit = 50) {
  const normalized = rel(query);
  const sortedFiles = [...files].sort(compare);
  const matchedFile = sortedFiles.find(candidate => candidate === normalized) ?? sortedFiles.find(candidate => candidate.endsWith(`/${normalized}`));
  if (matchedFile) {
    const refs = [...(graph.fileIncoming?.get(matchedFile) ?? [])]
      .sort((a, b) => compare(a.from, b.from) || a.line - b.line)
      .slice(0, limit);
    return { targetType: 'file', target: matchedFile, refs };
  }
  const needle = query.toLowerCase();
  const exact = [];
  const ci = [];
  for (const [file, local] of graph.declarations) {
    for (const [name, symbol] of local) {
      if (name !== query && name.toLowerCase() !== needle) continue;
      const key = `${file}\u0000${symbol.line}\u0000${name}`;
      const refs = [...(graph.symbolRefs?.get(key) ?? [])]
        .sort((a, b) => compare(a.from, b.from) || a.line - b.line);
      const entry = { file, line: symbol.line, name, kind: symbol.kind, refs };
      (name === query ? exact : ci).push(entry);
    }
  }
  const matches = (exact.length ? exact : ci)
    .sort((a, b) => b.refs.length - a.refs.length || compare(a.file, b.file) || a.line - b.line);
  let remaining = limit;
  const declarations = matches.map(item => {
    const sliced = item.refs.slice(0, remaining);
    remaining -= sliced.length;
    return { ...item, refs: sliced };
  });
  return { targetType: 'symbol', target: query, declarations };
}

export function computeFocusedRanks(files, graph, focusQueries) {
  const sortedFiles = [...files].sort(compare);
  const seeds = [];
  for (const raw of focusQueries) {
    const q = rel(raw.trim());
    if (!q) continue;
    const hit = sortedFiles.find(candidate => candidate === q) ?? sortedFiles.find(candidate => candidate.endsWith(`/${q}`));
    if (!hit) throw new Error(`Unknown focus file: ${raw}`);
    if (!seeds.includes(hit)) seeds.push(hit);
  }
  if (!seeds.length) throw new Error('--focus needs at least one indexed file');
  const neighbors = new Map(sortedFiles.map(file => [file, new Map()]));
  const addWeight = (a, b, w) => {
    const row = neighbors.get(a);
    if (!row || a === b) return;
    row.set(b, (row.get(b) ?? 0) + w);
  };
  for (const [from, targets] of graph.fileEdges ?? []) {
    for (const to of targets) {
      addWeight(from, to, 1.0);
      addWeight(to, from, 0.5);
    }
  }
  const damping = 0.85;
  const seedWeight = 1 / seeds.length;
  const seedSet = new Set(seeds);
  let scores = new Map(sortedFiles.map(file => [file, seedSet.has(file) ? seedWeight : 0]));
  for (let iter = 0; iter < 20; iter++) {
    const next = new Map(sortedFiles.map(file => [file, seedSet.has(file) ? (1 - damping) * seedWeight : 0]));
    for (const file of sortedFiles) {
      const rank = scores.get(file) ?? 0;
      if (rank === 0) continue;
      const edges = neighbors.get(file);
      let totalWeight = 0;
      for (const w of edges.values()) totalWeight += w;
      if (totalWeight === 0) {
        for (const seed of seeds) next.set(seed, next.get(seed) + damping * rank * seedWeight);
      } else {
        for (const [to, w] of edges) {
          next.set(to, next.get(to) + damping * rank * (w / totalWeight));
        }
      }
    }
    scores = next;
  }
  return {
    seeds,
    ranked: sortedFiles
      .map(file => ({ file, score: scores.get(file) ?? 0 }))
      .filter(item => item.score > 0)
      .sort((a, b) => (Math.abs(b.score - a.score) > 1e-12 ? b.score - a.score : compare(a.file, b.file)))
  };
}

// Classify the inventory, rather than the observed edges: a TS hub in a mixed
// project says nothing about the C++ files in the same module.
function coverageNotes(files) {
  const declarationOnly = new Set();
  let hasCpp = false;
  for (const file of files) {
    const ext = path.extname(file).toLowerCase();
    if (C_EXTENSIONS.has(ext)) {
      hasCpp = true;
      continue;
    }
    if (ext === '.rs' || MODULE_EXTENSIONS.includes(ext) || ext === '.py' || ext === '.go' || ext === '.java') continue;
    const language = treeLanguages[ext];
    declarationOnly.add(({ c_sharp: 'C#' })[language] ?? ext);
  }
  const notes = [];
  if (declarationOnly.size) {
    notes.push(`Declaration navigation only: ${[...declarationOnly].sort(compare).join(', ')}.`);
  }
  if (hasCpp) {
    notes.push('C/C++ sources and headers (including Qt C++): #include edges are file-level only; macros, conditional compilation, calls and Qt signal/slot connections are outside the reference graph.');
  }
  return notes;
}

function moduleInventory(files, records, config) {
  const groups = new Map();
  for (const file of files) {
    const module = moduleOf(file, config);
    if (!groups.has(module)) groups.set(module, { module, members: [], file, symbol: null });
    const group = groups.get(module);
    group.members.push(file);
    if (!group.symbol && records[file].symbols.length) {
      group.file = file;
      group.symbol = records[file].symbols[0];
    }
  }
  return [...groups.values()].sort((a, b) => compare(a.module, b.module));
}

function representativeLink({ file, symbol }, prefix) {
  const source = `${prefix}${link(file)}`;
  return symbol ? `[${escape(file)}:${symbol.line}](${source}#L${symbol.line}) (${escape(symbol.name)})` : `[${escape(file)}](${source})`;
}

function renderHubsPage({ files, records, graph, config, mapDirRel, indexFileRel, groups }) {
  const relRoot = '../'.repeat(mapDirRel.split('/').filter(Boolean).length);
  const indexFromMap = posixRel(mapDirRel, indexFileRel);
  const limit = Math.min(config.hubCount ?? 40, config.pageRows);
  const rows = hubRows(graph).slice(0, limit);
  const fileRows = rows.length ? [] : fileHubRows(graph).slice(0, limit);
  const total = files.reduce((sum, file) => sum + records[file].symbols.length, 0);
  const lines = [
    '# Hubs — most-referenced declarations',
    '',
    '<!-- Generated by doc/codemap.mjs; do not edit. -->',
    '',
    `[Root index](${indexFromMap})`,
    '',
    `${files.length} files · ${total} symbols · import edges: ${graph.stats.resolved} resolved, ${graph.stats.ambiguous} ambiguous, ${graph.stats.unresolved} unresolved.`,
    '',
    'Edges come from AST imports/re-exports (TS/JS including tsconfig path aliases, Python, Go, Java), Rust `use`, and local C/C++ `#include "..."`. External packages and missing paths stay unresolved. Ambiguous and unresolved imports are counted separately.',
    '',
    ...coverageNotes(files),
    ''
  ];
  if (rows.length) {
    lines.push('| Symbol | Kind | Module | In-degree | Line |', '| --- | --- | --- | ---: | --- |',
      ...rows.map(row => `| ${escape(row.name)} | ${escape(row.kind)} | ${moduleOf(row.file, config)} | ${row.count} | [${row.line}](${relRoot}${link(row.file)}#L${row.line}) |`));
  } else if (fileRows.length) {
    lines.push('No symbol-level import edges; ranking files by incoming file-level imports / `#include`:', '', '| File | Module | Importers |', '| --- | --- | ---: |',
      ...fileRows.map(row => `| [${escape(row.file)}](${relRoot}${link(row.file)}) | ${escape(moduleOf(row.file, config))} | ${row.count} |`));
  } else {
    lines.push('No resolved import edges. Browse by module:', '', '| Module | Files | Representative source |', '| --- | ---: | --- |',
      ...groups.slice(0, limit).map(group => `| ${escape(group.module)} | ${group.members.length} | ${representativeLink(group, relRoot)} |`));
    if (groups.length > limit) lines.push('', `Showing ${limit} of ${groups.length} modules. See the root index for all modules.`);
  }
  return [...lines, ''].join('\n');
}

export function renderOverview({ files, records, graph, config, tokens = 1024, focus = '' }) {
  const total = files.reduce((sum, file) => sum + records[file].symbols.length, 0);
  const lines = [];
  let remaining = tokens * 4; // Existing estimate: four UTF-16 code units per token.
  const append = line => {
    const cost = line.length + (lines.length ? 1 : 0);
    if (cost > remaining) return false;
    remaining -= cost;
    lines.push(line);
    return true;
  };
  const header = `# code map overview — ${files.length} files, ${total} symbols`;
  if (!append(header)) return '...'.slice(0, remaining);
  for (const note of coverageNotes(files)) append(`# ${note}`);
  append(`# import edges: ${graph.stats.resolved} resolved, ${graph.stats.ambiguous} ambiguous, ${graph.stats.unresolved} unresolved (lexical evidence)`);
  if (focus) {
    const { seeds, ranked } = computeFocusedRanks(files, graph, focus.split(','));
    append(`# focused PageRank around: ${seeds.join(', ')}`);
    const limit = Math.min(ranked.length, config.hubCount ?? 40);
    let shown = 0;
    for (; shown < limit; shown++) {
      const { file, score } = ranked[shown];
      const topSymbols = (records[file]?.symbols ?? []).filter(s => s.scope === '').slice(0, 4).map(s => `${s.name}:${s.line}`).join(', ');
      const row = `- ${file} [${moduleOf(file, config)}] score=${score.toFixed(3)}${topSymbols ? ` — ${topSymbols}` : ''}`;
      if (!append(row)) break;
    }
    if (shown < ranked.length) append(`omitted: ${ranked.length - shown} files (${shown} shown; raise --tokens or hubCount)`);
    return lines.join('\n');
  }
  const hubs = hubRows(graph);
  const fileHubs = hubs.length ? [] : fileHubRows(graph);
  const groups = (hubs.length || fileHubs.length) ? [] : moduleInventory(files, records, config);
  append(
    hubs.length
      ? '# most-referenced declarations first'
      : fileHubs.length
        ? '# most-included / imported files first'
        : '# No resolved import edges. Browse by module:'
  );
  const count = hubs.length || fileHubs.length || groups.length;
  let shown = 0;
  for (; shown < Math.min(count, config.hubCount ?? 40); shown++) {
    let row;
    if (hubs.length) {
      const hub = hubs[shown];
      row = `- ${hub.name} (${hub.kind}) ${moduleOf(hub.file, config)} ${hub.file}:${hub.line} ← ${hub.count}`;
    } else if (fileHubs.length) {
      const hub = fileHubs[shown];
      const first = (records[hub.file]?.symbols ?? [])[0];
      row = `- ${hub.file} [${moduleOf(hub.file, config)}] ← ${hub.count}${first ? ` (${escape(first.name)}:${first.line})` : ''}`;
    } else {
      const { module, members, file, symbol } = groups[shown];
      row = `- ${module} (${members.length} files) ${file}${symbol ? `:${symbol.line} ${escape(symbol.name)}` : ''}`;
    }
    if (!append(row)) break;
  }
  if (shown < count) append(`omitted: ${count - shown} rows (${shown} shown; raise --tokens or hubCount)`);
  return lines.join('\n');
}

export function searchSymbols(records, query, limit = 20) {
  const needle = query.toLowerCase();
  const hits = [];
  for (const [file, record] of Object.entries(records)) {
    for (const symbol of record.symbols) {
      const name = symbol.name.toLowerCase();
      const rank = name === needle ? 0 : name.startsWith(needle) ? 1 : name.includes(needle) ? 2 : -1;
      if (rank < 0) continue;
      hits.push({ rank, file, name: symbol.name, kind: symbol.kind, scope: symbol.scope, line: symbol.line });
    }
  }
  return hits
    .sort((a, b) => a.rank - b.rank || a.name.length - b.name.length || compare(a.file, b.file) || a.line - b.line)
    .slice(0, limit);
}

export function outlineOf(records, fileQuery) {
  const files = Object.keys(records).sort(compare);
  const query = rel(fileQuery);
  const file = files.find(candidate => candidate === query) ?? files.find(candidate => candidate.endsWith(`/${query}`));
  if (!file) throw new Error(`Unknown file: ${fileQuery}`);
  return { file, symbols: [...records[file].symbols].sort((a, b) => a.line - b.line) };
}

export async function generate(root = defaultRoot, { check = false, module: selected } = {}) {
  const { config, configText } = readConfig(root);
  const version = fingerprint(configText);
  const { files, records, parsed, cachePath } = await collectRecords(root, config, { check, selected, version });
  const mapDirRel = (config.outputDir || 'doc/codemap').replace(/\\/g, '/').replace(/\/+$/, '');
  const indexFileRel = (config.indexFile || 'doc/CODE_MAP_INDEX.md').replace(/\\/g, '/');
  const indexDirRel = path.posix.dirname(indexFileRel);
  const mapFromIndex = posixRel(indexDirRel === '.' ? '' : indexDirRel, mapDirRel);
  const indexFromMap = posixRel(mapDirRel, indexFileRel);
  const relRoot = '../'.repeat(mapDirRel.split('/').filter(Boolean).length);
  const graph = buildReferenceGraph(files, records, { root, config });

  const outputs = new Map();
  const groups = moduleInventory(files, records, config);
  const showRepresentative = graph.stats.resolved === 0;
  const index = [
    '# Code map index',
    '',
    '<!-- Generated by doc/codemap.mjs; do not edit. -->',
    '',
    `Read AGENTS.md → [hubs](${mapFromIndex}/hubs.md) → module → file/symbol page → source. [Method, commands and limits](CODE_MAP.md).`,
    '',
    ...coverageNotes(files),
    '',
    '| Module | Files | Symbols | Map |' + (showRepresentative ? ' Representative source |' : ''),
    '| --- | ---: | ---: | --- |' + (showRepresentative ? ' --- |' : '')
  ];
  let totalSymbols = 0;
  let diagnostics = 0;
  const sourceFromIndex = posixRel(indexDirRel, '.') + '/';
  for (const group of groups) {
    const { module, members } = group;
    const count = members.reduce((sum, file) => sum + records[file].symbols.length, 0);
    totalSymbols += count;
    index.push(`| ${module} | ${members.length} | ${count} | [open](${mapFromIndex}/${module}.md) |` + (showRepresentative ? ` ${representativeLink(group, sourceFromIndex)} |` : ''));
    const moduleRows = [];
    for (const file of members) {
      const record = records[file];
      diagnostics += record.diagnostics.length;
      const slug = file.replace(/[^a-zA-Z0-9.-]/g, '_') + '-' + hash(file).slice(0, 8);
      const pages = Math.max(1, Math.ceil(record.symbols.length / config.pageRows));
      const pageLinks = [];
      for (let i = 0; i < pages; i++) {
        const name = `${slug}-${i + 1}.md`;
        pageLinks.push(`[${i + 1}](${name})`);
        const rows = [
          '# ' + file,
          '',
          '<!-- Generated by doc/codemap.mjs; do not edit. -->',
          '',
          `[Module](${module}.md) · [Source](${relRoot}${link(file)}) · page ${i + 1}/${pages}`,
          '',
          `Source SHA-256: ${record.hash}`,
          '',
          '| Symbol | Kind | Scope | Line |',
          '| --- | --- | --- | ---: |'
        ];
        for (const symbol of record.symbols.slice(i * config.pageRows, (i + 1) * config.pageRows)) {
          rows.push(`| ${escape(symbol.name)} | ${escape(symbol.kind)} | ${escape(symbol.scope)} | [${symbol.line}](${relRoot}${link(file)}#L${symbol.line}) |`);
        }
        if (!record.symbols.length) rows.push('| (no extracted declarations) | | | |');
        if (record.diagnostics.length) {
          rows.push('', `Parser recovery: ${record.diagnostics.length} diagnostic(s). Inspect source; extraction may be incomplete.`, ...record.diagnostics.slice(0, 8).map(item => `- ${escape(item)}`));
        }
        outputs.set(`${mapDirRel}/${name}`, rows.join('\n') + '\n');
      }
      moduleRows.push(`| [${file}](${relRoot}${link(file)}) | ${record.symbols.length} | ${pageLinks.join(' ')} |`);
    }
    const chunks = Math.ceil(moduleRows.length / config.pageRows);
    for (let i = 0; i < chunks; i++) {
      const name = i ? `${module}-${i + 1}.md` : `${module}.md`;
      outputs.set(`${mapDirRel}/${name}`, [
        `# ${module}`,
        '',
        '<!-- Generated by doc/codemap.mjs; do not edit. -->',
        '',
        `[Root index](${indexFromMap})`,
        '',
        ...Array.from({ length: chunks }, (_, n) => `[Files ${n + 1}](${n ? `${module}-${n + 1}` : module}.md)`),
        '',
        '| File | Symbols | Symbol pages |',
        '| --- | ---: | --- |',
        ...moduleRows.slice(i * config.pageRows, (i + 1) * config.pageRows),
        ''
      ].join('\n'));
    }
  }
  outputs.set(`${mapDirRel}/hubs.md`, renderHubsPage({ files, records, graph, config, mapDirRel, indexFileRel, groups }));
  index.push(
    '',
    `Total: ${files.length} source files, ${totalSymbols} extracted symbols, ${diagnostics} parser diagnostics; import edges ${graph.stats.resolved} resolved / ${graph.stats.ambiguous} ambiguous / ${graph.stats.unresolved} unresolved.`,
    '',
    'Use declaration lines to navigate source. Runtime and macro-generated symbols are outside the index. Shell/PowerShell/BAT use lexical navigation.'
  );
  outputs.set(indexFileRel, index.join('\n') + '\n');

  const directory = path.join(root, ...mapDirRel.split('/'));
  const stale = fs.existsSync(directory) ? fs.readdirSync(directory).filter(name => name.endsWith('.md') && !outputs.has(`${mapDirRel}/${name}`)) : [];
  const changed = [...outputs].filter(([file, text]) => !fs.existsSync(path.join(root, file)) || normalize(fs.readFileSync(path.join(root, file), 'utf8')) !== text);
  if (!check) {
    fs.mkdirSync(directory, { recursive: true });
    for (const [file, text] of changed) {
      const targetPath = path.join(root, ...file.split('/'));
      fs.mkdirSync(path.dirname(targetPath), { recursive: true });
      fs.writeFileSync(targetPath, text);
    }
    for (const file of stale) fs.unlinkSync(path.join(directory, file));
    fs.mkdirSync(path.dirname(cachePath), { recursive: true });
    fs.writeFileSync(cachePath, JSON.stringify({ version, files: records }));
  }
  const result = { files: files.length, symbols: totalSymbols, diagnostics, parsed, changed: changed.length, deleted: stale.length, pages: outputs.size, edges: graph.stats };
  if (check && (changed.length || stale.length)) throw new Error(`Stale code map: ${JSON.stringify(result)}. Run ${runHint(root)} and include generated changes.`);
  return result;
}

async function loadProject(root) {
  const { config, configText } = readConfig(root);
  const version = fingerprint(configText);
  const { files, records } = await collectRecords(root, config, { check: false, version });
  return { config, files, records };
}

const usage = () => `Usage: node doc/codemap.mjs [command]

No command                         incremental generation (first run, config change, cross-module edit)
--module <name>                    refresh one module; needs a warm cache and no edits outside it
--check                            verify without writing; exits non-zero on drift
--find <name> [--limit N]          symbol lookup: path:line, kind, scope
--outline <file>                   every declaration of one file, in source order
--refs <name|file> [--limit N]     resolved importers / #include callers (import-level evidence only)
--map [--focus <file>] [--tokens N] budgeted hub ranking, or Personalized PageRank around focus file(s)
--json                             machine-readable output for --find, --outline and --refs
--help                             this text

Generation reads the Git working tree of each configured root; queries reuse the cache when it is
current. Set CODEMAP_REQUIRE_FROM when typescript/web-tree-sitter are not resolvable from the workspace.`;

if (process.argv[1] && path.resolve(process.argv[1]) === scriptPath) {
  try {
    const args = process.argv.slice(2);
    const options = { check: false, json: false, tokens: 1024, limit: 20 };
    const flagsWithValue = new Set(['--module', '--find', '--outline', '--refs', '--focus', '--tokens', '--limit']);
    const booleanFlags = new Set(['--check', '--map', '--json', '--help']);
    for (let i = 0; i < args.length; i++) {
      const arg = args[i];
      if (flagsWithValue.has(arg)) {
        const value = args[++i];
        if (value === undefined) throw new Error(`${arg} needs a value`);
        if (arg === '--tokens' || arg === '--limit') {
          const number = Number(value);
          if (!Number.isInteger(number) || number < 1) throw new Error(`${arg} needs a positive integer`);
          options[arg.slice(2)] = number;
        } else options[arg.slice(2)] = value;
      } else if (booleanFlags.has(arg)) options[arg.slice(2)] = true;
      else throw new Error(`Unknown argument: ${arg}`);
    }
    if (options.help) {
      console.log(usage());
    } else {
      const root = defaultRoot;
      if (options.find !== undefined || options.outline !== undefined || options.refs !== undefined || options.map) {
        const { config, files, records } = await loadProject(root);
        if (options.find !== undefined) {
          for (const note of coverageNotes(files)) console.error(note);
          const hits = searchSymbols(records, options.find, options.limit);
          if (options.json) console.log(JSON.stringify(hits, null, 1));
          else if (!hits.length) console.error(`no symbol matches "${options.find}"`);
          else console.log(hits.map(hit => `${hit.file}:${hit.line}\t${hit.kind}\t${hit.scope || '-'}\t${hit.name}`).join('\n'));
        } else if (options.outline !== undefined) {
          const result = outlineOf(records, options.outline);
          for (const note of coverageNotes([result.file])) console.error(note);
          if (options.json) console.log(JSON.stringify(result, null, 1));
          else console.log([`# ${result.file} — ${result.symbols.length} declarations`, ...result.symbols.map(symbol => `${String(symbol.line).padStart(5)}  ${symbol.kind}\t${symbol.scope ? `${symbol.scope}::` : ''}${symbol.name}`)].join('\n'));
        } else if (options.refs !== undefined) {
          const graph = buildReferenceGraph(files, records, { root, config });
          const result = findReferences(graph, files, options.refs, options.limit);
          for (const note of coverageNotes(files)) console.error(note);
          if (options.json) {
            console.log(JSON.stringify(result, null, 1));
          } else if (result.targetType === 'file') {
            if (!result.refs.length) console.error(`no resolved imports/#include reference "${result.target}" (import-level evidence only)`);
            else console.log([`# ${result.target} — ${result.refs.length} resolved importer(s) (import-level evidence only)`, ...result.refs.map(ref => `  ${ref.from}${ref.line ? `:${ref.line}` : ''}\t${ref.specifier}`)].join('\n'));
          } else {
            const totalRefs = result.declarations.reduce((sum, item) => sum + item.refs.length, 0);
            if (!result.declarations.length) console.error(`no declaration matches "${options.refs}"`);
            else if (!totalRefs) console.error(`no resolved imports reference "${options.refs}" (import-level evidence only)`);
            else {
              const out = [];
              for (const item of result.declarations) {
                out.push(`# ${item.name} (${item.kind}) ${item.file}:${item.line} — ${item.refs.length} resolved importer(s)`);
                for (const ref of item.refs) out.push(`  ${ref.from}${ref.line ? `:${ref.line}` : ''}\t${ref.specifier}`);
              }
              console.log(out.join('\n'));
            }
          }
        } else {
          const graph = buildReferenceGraph(files, records, { root, config });
          console.log(renderOverview({ files, records, graph, config, tokens: options.tokens, focus: options.focus || '' }));
        }
      } else {
        const result = await generate(root, { check: options.check, module: options.module });
        console.log(JSON.stringify(result));
      }
    }
  } catch (error) {
    console.error(error.message);
    process.exitCode = error.exitCode || 1;
  }
}
