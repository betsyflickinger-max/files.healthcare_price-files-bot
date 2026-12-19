package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

func TestReaderCounts(t *testing.T) {
	e := exclusions{Groups: map[string]string{"2": "outside", "3": "failed", "4": "empty"}, Complete: true}
	data := []byte(`{"billing_code":"123","negotiated_rates":[{"provider_references":[1,1],"negotiated_prices":[{"negotiated_rate":12}]},{"provider_references":[2,3,4,5],"negotiated_prices":[{},{}]},{"provider_groups":[{"npi":[7,8]}],"negotiated_prices":[]}]}`)
	var c counts
	var rows [][]string
	process(data, map[string][]uint32{"1": {0}}, []who{{"7", "9", "ein"}}, map[string]bool{"7": true}, false, &c, e, func(r [][]string) { rows = append(rows, r...) })
	process([]byte("{"), nil, nil, nil, false, &c, e, nil)
	want := counts{Items: 1, Invalid: 1, Rates: 3, NoPrice: 1, Unmatched: 1, Prices: 3, Unselected: 2, Mixed: 2, Failed: 1, Outside: 1, Empty: 1, Undefined: 1, Inline: 1}
	if !reflect.DeepEqual(c, want) || len(rows) != 1 || rows[0][8] != "12" {
		t.Fatalf("%+v %v", c, rows)
	}
	var total counts
	total.merge(c)
	total.merge(c)
	file := filepath.Join(t.TempDir(), "counts.json")
	total.save(file, 5, 2)
	b, err := os.ReadFile(file)
	var m map[string]int
	if err != nil || json.Unmarshal(b, &m) != nil || m["items_skipped_by_code_filter"] != 1 || m["price_entries_without_selected_provider"] != 4 {
		t.Fatalf("%s %v", b, err)
	}
	total.save(t.TempDir(), 5, 2)
}
func TestMissingEvidenceIsNotUndefined(t *testing.T) {
	var c counts
	c.missing("7", loadExclusions(filepath.Join(t.TempDir(), "missing")))
	c.missing("7", exclusions{Groups: map[string]string{"7": "ambiguous"}, Complete: true})
	if c.Unknown != 2 || c.Undefined != 0 {
		t.Fatal(c)
	}
}
