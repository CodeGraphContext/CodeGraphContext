// Independent compiler reference: never imports or executes subject project code.
// Usage: node this.cjs /absolute/path/to/typescript repo source-files.json out.json
const fs = require('node:fs');
const path = require('node:path');
const ts = require(process.argv[2]);
const root = path.resolve(process.argv[3]);
const files = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'));
let options = {};
const config = ts.findConfigFile(root, ts.sys.fileExists);
if (config) {
  const loaded = ts.readConfigFile(config, ts.sys.readFile);
  options = ts.parseJsonConfigFileContent(loaded.config || {}, ts.sys, path.dirname(config)).options;
}
options = {...options, allowJs: true, checkJs: true, noEmit: true, skipLibCheck: true};
const program = ts.createProgram(files, options);
const checker = program.getTypeChecker();
const declarations = [], calls = [], unresolved = [];
function nameOf(node) {
  if ((ts.isArrowFunction(node) || ts.isFunctionExpression(node)) &&
      ts.isVariableDeclaration(node.parent)) return node.parent.name.getText();
  if ((ts.isArrowFunction(node) || ts.isFunctionExpression(node)) &&
      ts.isPropertyAssignment(node.parent)) return node.parent.name.getText().replace(/^['"]|['"]$/g, '');
  if (node.name) return node.name.getText().replace(/^['"]|['"]$/g, '');
  return null;
}
function fact(node) {
  const source = node.getSourceFile();
  if (!source || !path.resolve(source.fileName).startsWith(root + path.sep)) return null;
  let name = nameOf(node);
  if (!name) return null;
  return {path: path.relative(root, source.fileName).split(path.sep).join('/'),
          name, line: source.getLineAndCharacterOfPosition(node.getStart()).line + 1};
}
function isFunction(node) {
  return ts.isFunctionDeclaration(node) || ts.isMethodDeclaration(node) ||
    ts.isFunctionExpression(node) || ts.isArrowFunction(node) ||
    ts.isGetAccessorDeclaration(node) || ts.isSetAccessorDeclaration(node);
}
for (const source of program.getSourceFiles()) {
  if (!files.includes(path.resolve(source.fileName))) continue;
  function visit(node, owner) {
    if (isFunction(node)) {
      const f = fact(node);
      if (f) { declarations.push({label: 'Function', ...f}); owner = f; }
    } else if (ts.isClassDeclaration(node) || ts.isInterfaceDeclaration(node)) {
      const f = fact(node);
      if (f) declarations.push({label: ts.isInterfaceDeclaration(node) ? 'Interface' : 'Class', ...f});
    }
    if (owner && ts.isCallExpression(node)) {
      const signature = checker.getResolvedSignature(node);
      let declaration = signature && signature.declaration;
      // The graph models calls to executable implementations; overload and
      // ambient signatures are checked separately as declaration nodes.
      if (declaration && !declaration.body && declaration.name) {
        const symbol = checker.getSymbolAtLocation(declaration.name);
        const implementations = symbol && symbol.declarations && symbol.declarations.filter(d => d.body);
        if (implementations && implementations.length === 1) declaration = implementations[0];
      }
      const target = declaration && fact(declaration);
      const site = {path: owner.path, line: source.getLineAndCharacterOfPosition(node.getStart()).line + 1,
                    text: node.expression.getText()};
      if (target) calls.push({from: owner, to: target, site});
      else unresolved.push(site);
    }
    ts.forEachChild(node, child => visit(child, owner));
  }
  visit(source, null);
}
const diagnostics = ts.getPreEmitDiagnostics(program).map(d => ({
  path: d.file ? path.relative(root, d.file.fileName) : null, code: d.code,
  message: ts.flattenDiagnosticMessageText(d.messageText, '\n')}));
fs.writeFileSync(process.argv[5], JSON.stringify({version: ts.version, options, declarations, calls, unresolved, diagnostics}, null, 2));
console.log(JSON.stringify({declarations: declarations.length, localCalls: calls.length,
                            unresolvedCalls: unresolved.length, diagnostics: diagnostics.length}));
