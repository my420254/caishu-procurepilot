package cache

import "testing"

func TestPrefixedKeyAndDisabledTry(t *testing.T) {
	if got := prefixed("parts:1"); got != "erp_sim:parts:1" {
		t.Fatalf("expected erp_sim:parts:1, got %q", got)
	}
	if got := prefixed("erp_sim:parts:1"); got != "erp_sim:parts:1" {
		t.Fatalf("expected idempotent prefix, got %q", got)
	}
	c := Try("")
	if c.Enabled() {
		t.Fatalf("expected disabled cache for empty addr")
	}
}
