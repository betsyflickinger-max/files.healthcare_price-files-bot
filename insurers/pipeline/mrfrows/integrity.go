package main

import (
	"encoding/json"
	"os"
)

// Only the reader's private temporary directory holds group IDs. The census
// receives counts, never the map. Missing evidence is distinct from zero.
type exclusions struct {
	Groups   map[string]string
	Complete bool
}

type counts struct {
	MissingFetch int64 `json:"prices_only_failed_fetch"`
	MissingRef   int64 `json:"prices_only_undefined"`
	NotSelected  int64 `json:"prices_only_outside_scope"`
	NoProvider   int64 `json:"prices_empty_or_no_provider"`
	Mixed        int64 `json:"prices_mixed_or_unknown"`
	Items        int64 `json:"items_decoded"`
	Invalid      int64 `json:"items_not_decoded"`
	Rates        int64 `json:"rate_groups"`
	NoPrice      int64 `json:"groups_without_prices"`
	Unmatched    int64 `json:"groups_without_selected_provider"`
	Prices       int64 `json:"price_entries"`
	Unselected   int64 `json:"price_entries_without_selected_provider"`
	Failed       int64 `json:"failed_fetch_reference_uses"`
	Outside      int64 `json:"out_of_scope_reference_uses"`
	Empty        int64 `json:"empty_group_reference_uses"`
	Undefined    int64 `json:"undefined_reference_uses"`
	Unknown      int64 `json:"unclassified_reference_uses"`
	Inline       int64 `json:"inline_npi_uses_outside_scope"`
}

func (c *counts) merge(o counts) {
	c.MissingFetch += o.MissingFetch
	c.MissingRef += o.MissingRef
	c.NotSelected += o.NotSelected
	c.NoProvider += o.NoProvider
	c.Mixed += o.Mixed
	c.Items += o.Items
	c.Invalid += o.Invalid
	c.Rates += o.Rates
	c.NoPrice += o.NoPrice
	c.Unmatched += o.Unmatched
	c.Prices += o.Prices
	c.Unselected += o.Unselected
	c.Failed += o.Failed
	c.Outside += o.Outside
	c.Empty += o.Empty
	c.Undefined += o.Undefined
	c.Unknown += o.Unknown
	c.Inline += o.Inline
}

// Flags combine multiple causes without double-counting a source price.
const (
	failed = 1 << iota
	outside
	empty
	undefined
	unknown
)

func (c *counts) unselected(reason int, n int64) {
	c.Unselected += n
	switch reason {
	case failed:
		c.MissingFetch += n
	case undefined:
		c.MissingRef += n
	case outside:
		c.NotSelected += n
	case empty, 0:
		c.NoProvider += n
	default:
		c.Mixed += n
	}
}

func (c *counts) missing(id string, e exclusions) int {
	switch e.Groups[id] {
	case "failed":
		c.Failed++
		return failed
	case "outside":
		c.Outside++
		return outside
	case "empty":
		c.Empty++
		return empty
	default:
		if e.Complete && e.Groups[id] == "" {
			c.Undefined++
			return undefined
		} else {
			c.Unknown++
			return unknown
		}
	}
}

func loadExclusions(path string) (e exclusions) {
	if path != "" {
		b, err := os.ReadFile(path)
		if err != nil || json.Unmarshal(b, &e) != nil {
			return exclusions{}
		}
	}
	return e
}

func (c counts) save(path string, items, rows int64) {
	if path == "" {
		return
	}
	payload := struct {
		counts
		Seen     int64 `json:"items_seen"`
		Filtered int64 `json:"items_skipped_by_code_filter"`
		Rows     int64 `json:"price_rows_emitted"`
	}{c, items, items - c.Items - c.Invalid, rows}
	if data, err := json.Marshal(payload); err == nil {
		// Optional telemetry must never make a successful read fail.
		_ = os.WriteFile(path, data, 0600)
	}
}
