// Independent Go parser/type-checker reference. Subject code is never executed.
// go run this.go ROOT EXPORTS.json OUTPUT.json
// Generate EXPORTS.json using `go list -export -deps -json .` in the subject.
package main

import (
	"encoding/json"
	"go/ast"
	"go/importer"
	"go/parser"
	"go/token"
	"go/types"
	"io"
	"os"
	"path/filepath"
	"strings"
)

type Package struct {
	Dir, ImportPath, Export string
	GoFiles                 []string
}
type Fact struct {
	Path  string `json:"path"`
	Name  string `json:"name"`
	Line  int    `json:"line"`
	Label string `json:"label,omitempty"`
}
type Call struct {
	From Fact `json:"from"`
	To   Fact `json:"to"`
	Line int  `json:"line"`
}

func main() {
	root, _ := filepath.Abs(os.Args[1])
	file, err := os.Open(os.Args[2])
	if err != nil {
		panic(err)
	}
	dec := json.NewDecoder(file)
	packages := []Package{}
	exports := map[string]string{}
	for {
		var p Package
		err := dec.Decode(&p)
		if err == io.EOF {
			break
		}
		if err != nil {
			panic(err)
		}
		packages = append(packages, p)
		exports[p.ImportPath] = p.Export
	}
	file.Close()
	fset := token.NewFileSet()
	declarations := []Fact{}
	calls := []Call{}
	diagnostics := []string{}
	fact := func(pos token.Pos, name, label string) Fact {
		p := fset.Position(pos)
		rel, _ := filepath.Rel(root, p.Filename)
		return Fact{filepath.ToSlash(rel), name, p.Line, label}
	}
	imp := importer.ForCompiler(fset, "gc", func(name string) (io.ReadCloser, error) { return os.Open(exports[name]) })
	for _, p := range packages {
		if p.Dir != root && !strings.HasPrefix(p.Dir, root+string(os.PathSeparator)) {
			continue
		}
		files := []*ast.File{}
		for _, name := range p.GoFiles {
			f, e := parser.ParseFile(fset, filepath.Join(p.Dir, name), nil, 0)
			if e != nil {
				diagnostics = append(diagnostics, e.Error())
				continue
			}
			files = append(files, f)
		}
		info := &types.Info{Uses: map[*ast.Ident]types.Object{}, Defs: map[*ast.Ident]types.Object{}, Selections: map[*ast.SelectorExpr]*types.Selection{}}
		conf := types.Config{Importer: imp, Error: func(e error) { diagnostics = append(diagnostics, e.Error()) }}
		_, _ = conf.Check(p.ImportPath, fset, files, info)
		for _, f := range files {
			for _, d := range f.Decls {
				fn, ok := d.(*ast.FuncDecl)
				if !ok {
					continue
				}
				from := fact(fn.Pos(), fn.Name.Name, "Function")
				declarations = append(declarations, from)
				if fn.Body == nil {
					continue
				}
				ast.Inspect(fn.Body, func(n ast.Node) bool {
					if _, ok := n.(*ast.FuncLit); ok {
						return false
					} // anonymous callback attribution is a separate check
					c, ok := n.(*ast.CallExpr)
					if !ok {
						return true
					}
					var obj types.Object
					switch e := c.Fun.(type) {
					case *ast.Ident:
						obj = info.Uses[e]
					case *ast.SelectorExpr:
						if s := info.Selections[e]; s != nil {
							obj = s.Obj()
						} else {
							obj = info.Uses[e.Sel]
						}
					}
					target, ok := obj.(*types.Func)
					if !ok {
						return true
					}
					pos := fset.Position(target.Pos())
					if pos.Filename == "" || !strings.HasPrefix(pos.Filename, root+string(os.PathSeparator)) {
						return true
					}
					calls = append(calls, Call{from, fact(target.Pos(), target.Name(), "Function"), fset.Position(c.Pos()).Line})
					return true
				})
			}
		}
	}
	// Parser-only declarations cover tests and inactive build-tag variants too.
	all := []Fact{}
	filepath.WalkDir(root, func(path string, d os.DirEntry, e error) error {
		if e != nil {
			return nil
		}
		if d.IsDir() && (d.Name() == ".git" || d.Name() == "vendor") {
			return filepath.SkipDir
		}
		if !strings.HasSuffix(path, ".go") {
			return nil
		}
		f, e := parser.ParseFile(fset, path, nil, 0)
		if e != nil {
			diagnostics = append(diagnostics, e.Error())
			return nil
		}
		ast.Inspect(f, func(n ast.Node) bool {
			switch x := n.(type) {
			case *ast.FuncDecl:
				all = append(all, fact(x.Pos(), x.Name.Name, "Function"))
			case *ast.TypeSpec:
				switch it := x.Type.(type) {
				case *ast.StructType:
					all = append(all, fact(x.Pos(), x.Name.Name, "Struct"))
				case *ast.InterfaceType:
					all = append(all, fact(x.Pos(), x.Name.Name, "Interface"))
					for _, field := range it.Methods.List {
						if _, ok := field.Type.(*ast.FuncType); ok {
							for _, name := range field.Names {
								all = append(all, fact(name.Pos(), name.Name, "Function"))
							}
						}
					}
				}
			}
			return true
		})
		return nil
	})
	out, _ := os.Create(os.Args[3])
	defer out.Close()
	json.NewEncoder(out).Encode(map[string]any{"declarations": declarations, "all_declarations": all, "calls": calls, "diagnostics": diagnostics})
}
