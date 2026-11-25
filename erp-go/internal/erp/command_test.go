package erp

import (
	"testing"

	"gorm.io/gorm"
)

func openTest(t *testing.T) *Service {
	t.Helper()
	return New(OpenTestDB(t))
}

func TestPendingOrderStillEditsWhenHeaderIsUnchanged(t *testing.T) {
	s := openTest(t)
	view, _, err := s.CreateOrder(OrderInput{
		OrderNumber: "PO-EDIT-1",
		Details:     []DetailInput{{PartID: 1, Quantity: 2, UnitPrice: 2680}},
	})
	if err != nil {
		t.Fatal(err)
	}
	id := view["id"].(int64)
	updated, err := s.UpdateOrder(id, OrderInput{
		Details: []DetailInput{{PartID: 1, Quantity: 2, UnitPrice: 2680, Remark: "换一条明细"}},
	})
	if err != nil {
		t.Fatal(err)
	}
	lines := updated["orderDetail"].([]map[string]any)
	if lines[0]["remark"] != "换一条明细" || lines[0]["quantity"] != 2 {
		t.Fatalf("pending edit lost: %#v", updated)
	}
}

func TestUpdateSkipsDetailsWhenApprovalWinsTheRace(t *testing.T) {
	s := openTest(t)
	view, _, err := s.CreateOrder(OrderInput{
		OrderNumber: "PO-RACE-1",
		Details:     []DetailInput{{PartID: 1, Quantity: 2, UnitPrice: 2680}},
	})
	if err != nil {
		t.Fatal(err)
	}
	id := view["id"].(int64)
	flipped := false
	s.DB.Callback().Update().Before("gorm:update").Register("flip-approved", func(tx *gorm.DB) {
		table := ""
		if tx.Statement != nil && tx.Statement.Schema != nil {
			table = tx.Statement.Schema.Table
		}
		if table == "" && tx.Statement != nil {
			table = tx.Statement.Table
		}
		if flipped || table != "orders" {
			return
		}
		flipped = true
		if err := tx.Exec("UPDATE orders SET status = 1 WHERE id = ?", id).Error; err != nil {
			t.Errorf("flip status: %v", err)
		}
	})
	t.Cleanup(func() { s.DB.Callback().Update().Remove("flip-approved") })

	_, err = s.UpdateOrder(id, OrderInput{
		Remark:  "should not land",
		Details: []DetailInput{{PartID: 1, Quantity: 9, UnitPrice: 2680}},
	})
	if err == nil || err.Error() != "only a pending order can be edited" {
		t.Fatal(err)
	}
	var line OrderDetail
	if err := s.DB.Where("order_id = ?", id).First(&line).Error; err != nil {
		t.Fatal(err)
	}
	if line.Quantity != 2 {
		t.Fatalf("approved order details rewritten to %d", line.Quantity)
	}
}
