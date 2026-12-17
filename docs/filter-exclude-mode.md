# Include / Exclude mode of a categorical filter (#1396)

A Select, MultiSelect or SegmentedControl filter keeps the rows whose value is selected (**Include**, the
default). In **Exclude** mode the selected values are removed and every other row is kept, including
values ingested later and rows with no value. Switching mode keeps the selected values.

- **Viewer**: the Include / Exclude switch sits on the filter's title row. The active-filters summary reads
  `not in: S1, S2`. The filter bar keeps the mode a filter is in but has no switch of its own.
- **YAML**: `exclude: true` on an interactive component starts it in Exclude mode (optional, `false` by
  default and omitted on export, so existing dashboards, links and seeds are unchanged). It is only valid
  for the three categorical controls. It reaches the stored component as `exclude`, which the viewer seeds
  its initial filter from (`default_value` is the starting selection).
- **Filter state**: the entry carries `exclude: true` (the server also reads `metadata.exclude`, which a
  split's "Other" panel already used). Absent means Include.
- **Shared links**: an excluded filter is written in the opaque `#filters=` form (the compact form has no
  field for it); an include-only link stays compact.
- **Server**: `process_metadata_and_filter` negates the value test (`(~is_in).fill_null(True)`); the mode
  is part of the cache key (`_generate_filter_hash`), travels through links (`filter_links`), and is read by
  the notebook export (`emit_predicate(..., exclude=)`) and the offline runtime (`bindFilters`,
  `extendFiltersViaLinks`). Pinned (time-travel) renders use the same code.
- `POST /filter_options/{id}` lists a column's values and does not depend on the filter's own selection, so
  it is unchanged.
