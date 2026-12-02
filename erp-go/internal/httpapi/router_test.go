package httpapi

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strconv"
	"sync"
	"testing"

	"erp-go/internal/erp"

	"github.com/gin-gonic/gin"
)

func TestMain(m *testing.M) {
	gin.SetMode(gin.TestMode)
	m.Run()
}

func newServer(t *testing.T) *gin.Engine {
	t.Helper()
	db := erp.OpenTestDB(t)
	return New(erp.New(db), nil, 0)
}

func call(t *testing.T, h http.Handler, method, path string, body any) map[string]any {
	t.Helper()
	out, err := callErr(h, method, path, body)
	if err != "" {
		t.Fatal(err)
	}
	return out
}

func callErr(h http.Handler, method, path string, body any) (map[string]any, string) {
	var buf bytes.Buffer
	if body != nil {
		if err := json.NewEncoder(&buf).Encode(body); err != nil {
			return nil, err.Error()
		}
	}
	req := httptest.NewRequest(method, path, &buf)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		return nil, fmt.Sprintf("%s %s http %d body %s", method, path, rec.Code, rec.Body.String())
	}
	var out map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
		return nil, fmt.Sprintf("json: %v body %s", err, rec.Body.String())
	}
	return out, ""
}

func codeOf(t *testing.T, env map[string]any) float64 {
	t.Helper()
	n, ok := env["code"].(float64)
	if !ok {
		t.Fatalf("code missing in %#v", env)
	}
	return n
}

func TestCatalogAndWarning(t *testing.T) {
	h := newServer(t)
	env := call(t, h, http.MethodGet, "/api/parts/search?name=谐波减速机", nil)
	if codeOf(t, env) != 200 {
		t.Fatal(env)
	}
	rows := env["data"].([]any)
	if len(rows) != 2 {
		t.Fatalf("want 2 harmonic drives, got %#v", rows)
	}
	warn := call(t, h, http.MethodGet, "/api/inventory/warning", nil)
	list := warn["data"].([]any)
	if len(list) != 1 {
		t.Fatalf("want the short LCS drive on warning, got %#v", list)
	}
	detail := list[0].(map[string]any)["partDetail"].(map[string]any)
	if detail["partCode"] != "LCS-25-100" {
		t.Fatalf("warning part = %#v", detail)
	}
	missing := call(t, h, http.MethodGet, "/api/parts/get/99999", nil)
	if codeOf(t, missing) != 404 {
		t.Fatal(missing)
	}
	page := call(t, h, http.MethodGet, "/api/suppliers/page?creditRating=A&current=1&size=10", nil)
	data := page["data"].(map[string]any)
	if data["total"].(float64) != 2 {
		t.Fatalf("supplier page %#v", data)
	}
}

func TestOutboundDoesNotOversell(t *testing.T) {
	h := newServer(t)
	found := call(t, h, http.MethodGet, "/api/parts/search?name=谐波减速机", nil)
	var partID float64
	for _, row := range found["data"].([]any) {
		item := row.(map[string]any)
		if item["partCode"] == "LCS-25-100" {
			partID = item["id"].(float64)
		}
	}
	if partID == 0 {
		t.Fatal("seed part missing")
	}
	path := "/api/inventory/outbound?partId=" + strconv.FormatInt(int64(partID), 10) + "&quantity=1"
	var wg sync.WaitGroup
	codes := make([]float64, 2)
	errs := make([]string, 2)
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			defer func() {
				if r := recover(); r != nil {
					errs[i] = fmt.Sprint(r)
				}
			}()
			env, err := callErr(h, http.MethodPost, path, nil)
			if err != "" {
				errs[i] = err
				return
			}
			n, ok := env["code"].(float64)
			if !ok {
				errs[i] = "missing code"
				return
			}
			codes[i] = n
		}(i)
	}
	wg.Wait()
	for _, err := range errs {
		if err != "" {
			t.Fatal(err)
		}
	}
	okN, denyN := 0, 0
	for _, c := range codes {
		switch c {
		case 200:
			okN++
		case 409:
			denyN++
		default:
			t.Fatalf("unexpected codes %v", codes)
		}
	}
	if okN != 1 || denyN != 1 {
		t.Fatalf("want one success and one insufficient, got %v", codes)
	}
	again := call(t, h, http.MethodPost, path, nil)
	if codeOf(t, again) != 409 {
		t.Fatalf("stock should stay empty, got %#v", again)
	}
}

func TestOrderIdempotentAndStatus(t *testing.T) {
	h := newServer(t)
	found := call(t, h, http.MethodGet, "/api/parts/search?name=伺服电机", nil)
	part := found["data"].([]any)[0].(map[string]any)
	body := map[string]any{
		"orderNumber": "PO-LAB-1",
		"totalAmount": part["purchasePrice"].(float64) * 2,
		"status":      4,
		"orderDetail": []map[string]any{{
			"partId": part["id"], "quantity": 2, "unitPrice": part["purchasePrice"],
		}},
	}
	first := call(t, h, http.MethodPost, "/api/orders/create", body)
	if codeOf(t, first) != 200 || first["message"] != "success" {
		t.Fatal(first)
	}
	order := first["data"].(map[string]any)
	if order["status"].(float64) != 0 {
		t.Fatalf("create must stay pending, got %#v", order)
	}
	second := call(t, h, http.MethodPost, "/api/orders/create", body)
	if second["message"] != "order already exists" {
		t.Fatal(second)
	}
	if second["data"].(map[string]any)["id"] != order["id"] {
		t.Fatalf("retry created another order: %#v", second)
	}
	id := strconv.FormatInt(int64(order["id"].(float64)), 10)
	jump := call(t, h, http.MethodPatch, "/api/orders/update-status/"+id+"?status=4", nil)
	if codeOf(t, jump) != 409 {
		t.Fatal(jump)
	}
	step := call(t, h, http.MethodPatch, "/api/orders/update-status/"+id+"?status=1", nil)
	if codeOf(t, step) != 200 || step["data"].(map[string]any)["status"].(float64) != 1 {
		t.Fatal(step)
	}
	stats := call(t, h, http.MethodGet, "/api/orders/statistics", nil)
	if stats["data"].(map[string]any)["orderCount"].(float64) != 1 {
		t.Fatal(stats)
	}
	details := call(t, h, http.MethodGet, "/api/orders/search-details?partName=伺服电机", nil)
	if len(details["data"].([]any)) != 1 {
		t.Fatal(details)
	}
	edit := map[string]any{
		"remark": "approved orders stay frozen",
		"orderDetail": []map[string]any{{
			"partId": part["id"], "quantity": 9, "unitPrice": part["purchasePrice"],
		}},
	}
	rejected := call(t, h, http.MethodPut, "/api/orders/update/"+id, edit)
	if codeOf(t, rejected) != 400 {
		t.Fatal(rejected)
	}
	got := call(t, h, http.MethodGet, "/api/orders/get/"+id, nil)
	lines := got["data"].(map[string]any)["orderDetail"].([]any)
	if lines[0].(map[string]any)["quantity"].(float64) != 2 {
		t.Fatalf("approved order details changed: %#v", got)
	}
}

func TestEnterpriseAuthMetricsHealthAndPostgresBarrier(t *testing.T) {
	db := erp.OpenTestDB(t)
	h := NewWithAuth(erp.New(db), nil, 1.0, "erp-secret-token")

	// 1. Healthz, Readyz & Metrics
	for _, path := range []string{"/healthz", "/readyz", "/metrics"} {
		req := httptest.NewRequest(http.MethodGet, path, nil)
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != http.StatusOK {
			t.Fatalf("%s status=%d body=%s", path, rec.Code, rec.Body.String())
		}
		if path == "/metrics" && !bytes.Contains(rec.Body.Bytes(), []byte("erp_http_requests_total")) {
			t.Fatalf("/metrics missing erp_http_requests_total")
		}
	}

	// 2. Zero-trust API auth gate: both GET and write endpoints require valid Bearer token when apiToken is set
	for _, tc := range []struct {
		name   string
		method string
		path   string
		auth   string
	}{
		{"missing_header_get", http.MethodGet, "/api/parts/page", ""},
		{"wrong_token_get", http.MethodGet, "/api/parts/page", "Bearer wrong-token"},
		{"missing_header_post", http.MethodPost, "/api/suppliers/create", ""},
		{"wrong_token_post", http.MethodPost, "/api/suppliers/create", "Bearer wrong-token"},
		{"empty_bearer_patch", http.MethodPatch, "/api/suppliers/update-status/1", "Bearer "},
		{"no_bearer_prefix_put", http.MethodPut, "/api/orders/update/1", "erp-secret-token"},
	} {
		var bodyBuf *bytes.Buffer
		if tc.method == http.MethodGet {
			bodyBuf = bytes.NewBuffer(nil)
		} else {
			bodyBuf = bytes.NewBufferString(`{"supplierCode":"S-999","name":"Test"}`)
		}
		req := httptest.NewRequest(tc.method, tc.path, bodyBuf)
		if tc.method != http.MethodGet {
			req.Header.Set("Content-Type", "application/json")
		}
		if tc.auth != "" {
			req.Header.Set("Authorization", tc.auth)
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != http.StatusUnauthorized {
			t.Fatalf("%s expected 401, got %d body=%s", tc.name, rec.Code, rec.Body.String())
		}
	}

	okGetReq := httptest.NewRequest(http.MethodGet, "/api/parts/page", nil)
	okGetReq.Header.Set("Authorization", "Bearer erp-secret-token")
	okGetRec := httptest.NewRecorder()
	h.ServeHTTP(okGetRec, okGetReq)
	if okGetRec.Code != http.StatusOK {
		t.Fatalf("GET with valid Bearer expected 200, got %d", okGetRec.Code)
	}

	// 3. Valid Bearer token succeeds & triggers 429 rate limit on burst overflow (rps=1.0 => burst=2)
	var got429 bool
	for i := 0; i < 4; i++ {
		body := fmt.Sprintf(`{"supplierCode":"S-RL-%d","name":"Test %d"}`, i, i)
		req := httptest.NewRequest(http.MethodPost, "/api/suppliers/create", bytes.NewBufferString(body))
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Authorization", "bearer erp-secret-token")
		req.RemoteAddr = "10.0.0.8:12345"
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		var resp map[string]any
		if err := json.Unmarshal(rec.Body.Bytes(), &resp); err == nil && codeOf(t, resp) == 429 {
			got429 = true
			break
		}
	}
	if !got429 {
		t.Fatalf("expected rate limiter to return code 429 after exceeding burst")
	}

	// 4. Real PostgreSQL + dtm-labs/client concurrent BranchBarrier verification
	svc := erp.New(db)
	pgHandler := NewWithAuth(svc, nil, 0, "pg-secret")
	orderNum := "PO-PG-CONC-1"

	psReq := httptest.NewRequest(http.MethodGet, "/api/parts/search?name=伺服电机", nil)
	psReq.Header.Set("Authorization", "Bearer pg-secret")
	psRec := httptest.NewRecorder()
	pgHandler.ServeHTTP(psRec, psReq)
	var partSearch map[string]any
	if err := json.Unmarshal(psRec.Body.Bytes(), &partSearch); err != nil {
		t.Fatalf("partSearch decode: %v", err)
	}
	part := partSearch["data"].([]any)[0].(map[string]any)
	orderBody, _ := json.Marshal(map[string]any{
		"orderNumber": orderNum,
		"totalAmount": part["purchasePrice"].(float64) * 2,
		"orderDetail": []map[string]any{{
			"partId": part["id"], "quantity": 2, "unitPrice": part["purchasePrice"],
		}},
	})

	const workers = 4
	var wg sync.WaitGroup
	codes := make([]int, workers)
	msgs := make([]string, workers)
	for w := 0; w < workers; w++ {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			req := httptest.NewRequest(http.MethodPost, "/api/orders/create", bytes.NewReader(orderBody))
			req.Header.Set("Content-Type", "application/json")
			req.Header.Set("Authorization", "Bearer pg-secret")
			rec := httptest.NewRecorder()
			pgHandler.ServeHTTP(rec, req)
			var resp map[string]any
			if err := json.Unmarshal(rec.Body.Bytes(), &resp); err == nil {
				codes[idx] = int(codeOf(t, resp))
				msgs[idx], _ = resp["message"].(string)
			}
		}(w)
	}
	wg.Wait()

	createdCount, idempCount := 0, 0
	for i := 0; i < workers; i++ {
		if codes[i] != 200 {
			t.Fatalf("concurrent order create worker %d failed: code=%d msg=%s", i, codes[i], msgs[i])
		}
		if msgs[i] == "order already exists" {
			idempCount++
		} else {
			createdCount++
		}
	}
	if createdCount != 1 || idempCount != workers-1 {
		t.Fatalf("expected 1 create + %d idempotent hits, got created=%d idempotent=%d (msgs=%v)", workers-1, createdCount, idempCount, msgs)
	}
}

func TestTraceIDPropagationAndSanitization(t *testing.T) {
	r := New(nil, nil, 0)

	// 1. Valid X-Trace-Id is echoed
	req := httptest.NewRequest(http.MethodGet, "/healthz", nil)
	req.Header.Set("X-Trace-Id", "erp-trace-001")
	rec := httptest.NewRecorder()
	r.ServeHTTP(rec, req)
	if got := rec.Header().Get("X-Trace-Id"); got != "erp-trace-001" {
		t.Fatalf("expected echoed X-Trace-Id=erp-trace-001, got %q", got)
	}

	// 2. W3C traceparent extracts 32-hex trace_id
	req2 := httptest.NewRequest(http.MethodGet, "/healthz", nil)
	req2.Header.Set("traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01")
	rec2 := httptest.NewRecorder()
	r.ServeHTTP(rec2, req2)
	if got := rec2.Header().Get("X-Trace-Id"); got != "4bf92f3577b34da6a3ce929d0e0e4736" {
		t.Fatalf("expected traceparent trace_id, got %q", got)
	}

	// 3. Hostile or missing header falls back to UUIDv7 (36 chars)
	req3 := httptest.NewRequest(http.MethodGet, "/healthz", nil)
	req3.Header.Set("X-Trace-Id", "bad\ntrace with spaces")
	rec3 := httptest.NewRecorder()
	r.ServeHTTP(rec3, req3)
	if got := rec3.Header().Get("X-Trace-Id"); len(got) != 36 {
		t.Fatalf("expected generated 36-char UUIDv7, got %q", got)
	}
}

func TestOrderSoDPreventsSelfApproval(t *testing.T) {
	h := newServer(t)
	partSearch := call(t, h, http.MethodGet, "/api/parts/search?name=伺服电机", nil)
	part := partSearch["data"].([]any)[0].(map[string]any)
	partID := int64(part["id"].(float64))
	price := part["purchasePrice"].(float64)

	bodyBytes, _ := json.Marshal(map[string]any{
		"orderNumber": "PO-SOD-TEST-001",
		"totalAmount": price * 3,
		"orderDetail": []map[string]any{{"partId": partID, "quantity": 3, "unitPrice": price}},
	})
	req := httptest.NewRequest(http.MethodPost, "/api/orders/create", bytes.NewReader(bodyBytes))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-User-Id", "approver-1")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	var createResp map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &createResp); err != nil {
		t.Fatalf("decode createResp: %v", err)
	}
	if codeOf(t, createResp) != 200 {
		t.Fatalf("create failed: %v", createResp)
	}
	orderData := createResp["data"].(map[string]any)
	if orderData["createdBy"] != "approver-1" {
		t.Fatalf("expected createdBy=approver-1, got %v", orderData["createdBy"])
	}
	orderID := int64(orderData["id"].(float64))

	// Same user approver-1 trying to approve own order -> 403 SoD violation
	selfReq := httptest.NewRequest(http.MethodPatch, fmt.Sprintf("/api/orders/update-status/%d?status=1", orderID), nil)
	selfReq.Header.Set("X-User-Id", "approver-1")
	selfRec := httptest.NewRecorder()
	h.ServeHTTP(selfRec, selfReq)
	var selfResp map[string]any
	_ = json.Unmarshal(selfRec.Body.Bytes(), &selfResp)
	if codeOf(t, selfResp) != 403 {
		t.Fatalf("expected 403 SoD rejection for self-approval, got %v", selfResp)
	}

	// Peer approver-2 can approve -> 200
	peerReq := httptest.NewRequest(http.MethodPatch, fmt.Sprintf("/api/orders/update-status/%d?status=1", orderID), nil)
	peerReq.Header.Set("X-User-Id", "approver-2")
	peerRec := httptest.NewRecorder()
	h.ServeHTTP(peerRec, peerReq)
	var peerResp map[string]any
	_ = json.Unmarshal(peerRec.Body.Bytes(), &peerResp)
	if codeOf(t, peerResp) != 200 {
		t.Fatalf("expected 200 for peer approver-2, got %v", peerResp)
	}
}
