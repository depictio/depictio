"""Turn the GenomeSpy MERFISH section-yearbook table into Parquet/TSV for a local run.

The dataset (Allen Institute MERFISH, 3.9M cells, CC BY-NC) is NOT part of this
repository and must not be copied into it: keep input and output outside the
tree. Convert it, then ingest the result as a table collection.

    python dev/merfish_yearbook/convert.py ~/Data/genomespy-examples/merfish/full-section-yearbook-cells.arrow.gz \
        ~/Data/genomespy-examples/merfish/cells.parquet

Dictionary columns are decoded to strings. A `.tsv` output extension writes a
tab-separated file instead. The tile that reads it:

    viz_kind: spatial_cells
    config:
      renderer: genomespy
      cell_id_col: cellId
      x_col: spatialX
      y_col: spatialY
      section_col: section
      embedding_x_col: umapX
      embedding_y_col: umapY
      category_cols: [cellGroup, subclass, region]
      rank_col: drawRank
      selection_enabled: true
"""

from __future__ import annotations

import argparse
import gzip
from pathlib import Path

import pyarrow as pa
import pyarrow.ipc as ipc
import pyarrow.parquet as pq


def read_table(path: Path) -> pa.Table:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as fh:
        data = fh.read()
    try:
        return ipc.open_file(pa.BufferReader(data)).read_all()
    except pa.ArrowInvalid:
        return ipc.open_stream(pa.BufferReader(data)).read_all()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("source", type=Path, help="the .arrow or .arrow.gz file")
    parser.add_argument("target", type=Path, help="output .parquet or .tsv, outside the repository")
    args = parser.parse_args()

    table = read_table(args.source)
    decoded = [
        field.name for field in table.schema if pa.types.is_dictionary(field.type)
    ]
    for name in decoded:
        i = table.schema.get_field_index(name)
        table = table.set_column(i, name, table.column(i).cast(pa.string()))
    if args.target.suffix == ".tsv":
        import pyarrow.csv as pacsv

        pacsv.write_csv(table, args.target, write_options=pacsv.WriteOptions(delimiter="\t"))
    else:
        pq.write_table(table, args.target, compression="zstd")
    print(f"{table.num_rows} cells, {table.num_columns} columns -> {args.target}")


if __name__ == "__main__":
    main()
