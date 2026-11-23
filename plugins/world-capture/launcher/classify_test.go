package main

import "testing"

// 报错里的字样归类：限流、额度这几个词只认整词或整句，原文里碰巧带着它们的后半截、文件名不算。
func TestClassifyBusyWordsNeedWholeWords(t *testing.T) {
	for _, c := range []struct{ stderr, class string }{
		{"Quota exceeded. Check your plan and billing details.", "model_unavailable"},
		{"You exceeded your current quota, please check your plan and billing details.", "model_unavailable"},
		{`{"error":{"code":"insufficient_quota"}}`, "model_unavailable"},
		{"rate limit reached for requests", "model_unavailable"},
		{`{"type":"rate_limit_error"}`, "model_unavailable"},
		{"API Error: 529 Overloaded", "model_unavailable"},
		{"failed while processing input: 改了 quota.rs", "other"},
		{"failed while processing input: 引号用 quotation marks", "other"},
		{"failed while processing input: keep a separate limit per team", "other"},
		{"failed while processing input: generate_limit 参数", "other"},
		{"Please run /login", "login_invalid"},
		{"failed while processing input: 见 /loginfo 页", "other"},
	} {
		got := classify(cliResult{events: 1}, "codex", 1, false, c.stderr, false)
		if class := get(got, "class").s; class != c.class {
			t.Errorf("%q 归成 %s，应是 %s", c.stderr, class, c.class)
		}
	}
}
