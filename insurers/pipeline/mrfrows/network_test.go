package main

import (
	"encoding/json"
	"testing"
)

func TestPriceNetwork(t *testing.T) {
	old, prior := traceEnabled, labels
	defer func() { traceEnabled = old; labels = prior }()
	traceEnabled = true
	labels = map[string][]string{"1": {"North"}, "2": {"South"}, "3": {"IN NETWORK", "OUT OF NETWORK"}}
	data := []byte(`{"billing_code":"12345","negotiated_rates":[{"provider_references":[1,1],"negotiated_prices":[{"negotiated_rate":12}]},{"provider_references":[2],"negotiated_prices":[{"negotiated_rate":24}]},{"provider_references":[1,2],"negotiated_prices":[{"negotiated_rate":33}]},{"provider_references":[3],"negotiated_prices":[{"negotiated_rate":44}]},{"provider_groups":[{"npi":[7]}],"negotiated_prices":[{"negotiated_rate":55}]}]}`)
	var rows [][]string
	process(data, map[string][]uint32{"1": {0}, "2": {0}, "3": {0}}, []who{{"7", "9", "ein"}}, map[string]bool{"7": true}, false, &counts{}, exclusions{}, func(x [][]string) { rows = append(rows, x...) })
	if len(rows) != 5 {
		t.Fatal(rows)
	}
	for i, expected := range []string{"North", "South", "", "", ""} {
		var refs map[string][]string
		if len(rows[i]) != 21 || rows[i][20] != expected || json.Unmarshal([]byte(rows[i][19]), &refs) != nil || len(refs) == 0 {
			t.Fatal(rows[i])
		}
		if i == 2 && len(refs) != 2 {
			t.Fatal(refs)
		}
	}
	remember("1", `["South"]`)
	if len(labels["1"]) != 0 {
		t.Fatal("conflicting definition")
	}
}
