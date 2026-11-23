package main

import (
	"go/ast"
	goparser "go/parser"
	"go/token"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// 目标一时改不了名（Windows 上杀毒、索引占着文件）：这里用一个过 50ms 才删掉的非空目录占住目标。
func TestReplaceFileWaitsOutABusyTarget(t *testing.T) {
	dir := t.TempDir()
	target := filepath.Join(dir, "state.json")
	if err := os.MkdirAll(filepath.Join(target, "held"), 0o700); err != nil {
		t.Fatal(err)
	}
	go func() {
		time.Sleep(50 * time.Millisecond)
		os.RemoveAll(target)
	}()
	if !replaceFile(target, "{}\n", dir) {
		t.Fatal("目标占用 50ms 就放弃了：replaceFile 要有界重试")
	}
	if b, err := os.ReadFile(target); err != nil || string(b) != "{}\n" {
		t.Fatalf("替换后的内容 %q %v", b, err)
	}
}

func TestReplaceFileGivesUpOnATargetThatStaysBusy(t *testing.T) {
	dir := t.TempDir()
	target := filepath.Join(dir, "state.json")
	if err := os.MkdirAll(filepath.Join(target, "held"), 0o700); err != nil {
		t.Fatal(err)
	}
	start := time.Now()
	if replaceFile(target, "{}\n", dir) {
		t.Fatal("目标一直占着却报成功")
	}
	if elapsed := time.Since(start); elapsed > 2*time.Second {
		t.Fatalf("重试没有上限：等了 %v", elapsed)
	}
	if entries, _ := os.ReadDir(dir); len(entries) != 1 {
		t.Fatalf("临时文件没删干净：%v", entries)
	}
}

// 写状态文件只经 replaceFile：直接 os.Rename 就没有重试，这种漏法在组件和移植时各出过一次。
func TestOnlyReplaceFileRenames(t *testing.T) {
	allowed := map[string]int{
		"files.go": 1, // replaceFile 自己
		"round.go": 1, // 把过期的锁挪开：失败时调用方另有处理，不写状态
	}
	found := map[string]int{}
	paths, _ := filepath.Glob("*.go")
	for _, path := range paths {
		if strings.HasSuffix(path, "_test.go") {
			continue
		}
		file, err := goparser.ParseFile(token.NewFileSet(), path, nil, 0)
		if err != nil {
			t.Fatal(err)
		}
		ast.Inspect(file, func(n ast.Node) bool {
			if sel, ok := n.(*ast.SelectorExpr); ok && sel.Sel.Name == "Rename" {
				if pkg, ok := sel.X.(*ast.Ident); ok && pkg.Name == "os" {
					found[path]++
				}
			}
			return true
		})
	}
	for path, count := range found {
		if allowed[path] != count {
			t.Errorf("%s 直接调了 %d 次 os.Rename（允许 %d 次）：写状态文件改用 replaceFile，它带有界重试", path, count, allowed[path])
		}
	}
	for path, count := range allowed {
		if found[path] != count {
			t.Errorf("%s 允许 %d 次 os.Rename，实际 %d 次：把清单改准", path, count, found[path])
		}
	}
}
