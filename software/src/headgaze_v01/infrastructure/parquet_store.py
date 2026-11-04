from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator, Optional
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from headgaze_v01.api.errors import HeadGazeError, ErrorCode
from headgaze_v01.domain.gaze_schema import (
    assert_gaze_schema_compatible,
    build_ais_gaze_extension_fields,
    build_gaze_samples_schema,
)

class ParquetStore:
    def __init__(self, row_group_size: int = 50000) -> None:
        self.row_group_size = row_group_size

    @staticmethod
    def _resolve_gaze_projection(
        expected_schema: pa.Schema,
        file_schema: pa.Schema,
        columns: Optional[list[str]],
    ) -> tuple[list[str], dict[str, pa.Field]]:
        """Resolve shared columns plus a validated, explicitly requested AIS suffix.

        The shared gaze API remains stable by default. AIS raw blink lineage is
        queryable only when the stored table carries the complete supported
        extension and matching policy metadata.
        """

        proj_cols = list(columns) if columns else list(expected_schema.names)
        base_fields = {field.name: field for field in expected_schema}
        ais_fields = build_ais_gaze_extension_fields()
        ais_field_map = {field.name: field for field in ais_fields}
        requested_ais = set(proj_cols) & set(ais_field_map)
        valid_cols = set(base_fields)
        if requested_ais:
            ais_names = set(ais_field_map)
            if not ais_names.issubset(file_schema.names):
                raise HeadGazeError(
                    ErrorCode.COLUMN_NOT_ALLOWED,
                    "AIS optional gaze columns are unavailable in this recording",
                )
            try:
                assert_gaze_schema_compatible(file_schema)
            except ValueError as exc:
                raise HeadGazeError(
                    ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                    f"AIS optional gaze columns have invalid schema metadata: {exc}",
                ) from exc
            valid_cols.update(ais_names)

        invalid_cols = set(proj_cols) - valid_cols
        if invalid_cols:
            raise HeadGazeError(
                ErrorCode.COLUMN_NOT_ALLOWED,
                f"Requested columns not in allowlist: {sorted(invalid_cols)}",
            )
        return proj_cols, {**base_fields, **ais_field_map}

    def read_gaze_page(
        self,
        parquet_path: Path,
        columns: Optional[list[str]] = None,
        start_sample_id: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        if not parquet_path.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Parquet file not found at '{parquet_path}'",
            )

        pf = pq.ParquetFile(parquet_path)
        expected_schema = build_gaze_samples_schema()
        proj_cols, projection_fields = self._resolve_gaze_projection(
            expected_schema, pf.schema_arrow, columns
        )
        total_rows = pf.metadata.num_rows
        available_columns = set(pf.schema_arrow.names)
        read_columns = [column for column in proj_cols if column in available_columns]

        if total_rows == 0 or start_sample_id >= total_rows:
            return {
                "sample_id_start": start_sample_id,
                "sample_id_end": start_sample_id,
                "total_rows_returned": 0,
                "next_cursor": None,
                "columns": proj_cols,
                "rows": [],
            }

        target_start = start_sample_id
        target_end = min(total_rows, start_sample_id + limit)

        tables_to_concat: list[pa.Table] = []
        accumulated = 0
        for rg_i in range(pf.num_row_groups):
            rg_num_rows = pf.metadata.row_group(rg_i).num_rows
            rg_start = accumulated
            rg_end = accumulated + rg_num_rows
            accumulated = rg_end

            if rg_end <= target_start:
                continue
            if rg_start >= target_end:
                break

            rg_table = pf.read_row_group(rg_i, columns=read_columns)
            slice_start = max(0, target_start - rg_start)
            slice_length = min(len(rg_table) - slice_start, target_end - (rg_start + slice_start))
            tables_to_concat.append(rg_table.slice(slice_start, slice_length))

        if tables_to_concat:
            sliced_table = pa.concat_tables(tables_to_concat)
        else:
            sliced_table = pa.Table.from_batches([], schema=pf.schema_arrow)

        missing_columns = [
            column for column in proj_cols if column not in sliced_table.column_names
        ]
        for column in missing_columns:
            field = projection_fields[column]
            sliced_table = sliced_table.append_column(
                field,
                pa.nulls(len(sliced_table), type=field.type),
            )
        sliced_table = sliced_table.select(proj_cols)

        pydict = sliced_table.to_pydict()
        rows_total = len(sliced_table)
        
        rows: list[dict[str, Any]] = []
        for i in range(rows_total):
            row_dict = {col: pydict[col][i] for col in proj_cols}
            rows.append(row_dict)

        sample_start = rows[0]["sample_id"] if rows and "sample_id" in rows[0] else start_sample_id
        sample_end = rows[-1]["sample_id"] if rows and "sample_id" in rows[-1] else (start_sample_id + max(0, rows_total - 1))
        next_cursor = (sample_end + 1) if (rows_total == limit and (sample_end + 1) < total_rows) else None

        return {
            "sample_id_start": sample_start,
            "sample_id_end": sample_end,
            "total_rows_returned": rows_total,
            "next_cursor": next_cursor,
            "columns": proj_cols,
            "rows": rows,
        }

    def read_gaze_time_window_page(
        self,
        parquet_path: Path,
        *,
        start_us: int,
        end_us: int,
        offset: int = 0,
        limit: int = 100,
        columns: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Read a bounded page matching an exact inclusive session-time range.

        ``offset`` counts rows after the time predicate, so callers can page
        irregular or duplicated timestamps without estimating a sample index.
        The scan retains at most one Parquet row group plus the requested page.
        """
        if not parquet_path.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Parquet file not found at '{parquet_path}'",
            )
        if end_us < start_us:
            raise ValueError("end_us must be greater than or equal to start_us")
        if offset < 0 or limit < 1:
            raise ValueError("offset must be nonnegative and limit must be positive")

        pf = pq.ParquetFile(parquet_path)
        expected_schema = build_gaze_samples_schema()
        proj_cols, projection_fields = self._resolve_gaze_projection(
            expected_schema, pf.schema_arrow, columns
        )
        available_columns = set(pf.schema_arrow.names)
        if "t_session_us" not in available_columns:
            raise HeadGazeError(
                ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                "gaze_samples.parquet is missing required t_session_us time data",
            )
        read_columns = [
            name for name in dict.fromkeys([*proj_cols, "t_session_us"])
            if name in available_columns
        ]
        time_column_index = pf.schema_arrow.get_field_index("t_session_us")
        remaining_offset = offset
        remaining_limit = limit
        output_tables: list[pa.Table] = []
        has_more = False

        for row_group_index in range(pf.num_row_groups):
            row_group = pf.metadata.row_group(row_group_index)
            time_stats = row_group.column(time_column_index).statistics
            if time_stats is not None and time_stats.has_min_max:
                if time_stats.max < start_us or time_stats.min > end_us:
                    continue

            group = pf.read_row_group(row_group_index, columns=read_columns)
            times = group["t_session_us"]
            mask = pc.and_(pc.greater_equal(times, start_us), pc.less_equal(times, end_us))
            matching = pc.filter(group, mask)
            match_count = matching.num_rows
            if match_count == 0:
                continue
            if remaining_offset >= match_count:
                remaining_offset -= match_count
                continue

            take_count = min(remaining_limit, match_count - remaining_offset)
            output_tables.append(matching.slice(remaining_offset, take_count))
            remaining_limit -= take_count
            remaining_offset = 0
            if remaining_limit == 0:
                # Conservatively advertise one final cursor when a page fills
                # exactly. An empty follow-up page terminates pagination.
                has_more = True
                break

        if output_tables:
            selected_table = pa.concat_tables(output_tables)
        else:
            selected_table = pa.table({name: [] for name in read_columns})

        for name in proj_cols:
            if name not in selected_table.column_names:
                selected_table = selected_table.append_column(
                    projection_fields[name],
                    pa.nulls(selected_table.num_rows, type=projection_fields[name].type),
                )
        selected_table = selected_table.select(proj_cols)
        pydict = selected_table.to_pydict()
        rows = [
            {name: pydict[name][row_index] for name in proj_cols}
            for row_index in range(selected_table.num_rows)
        ]
        next_cursor = offset + len(rows) if has_more and rows else None
        return {
            "start_us": start_us,
            "end_us": end_us,
            "offset": offset,
            "total_rows_returned": len(rows),
            "next_cursor": next_cursor,
            "columns": list(proj_cols),
            "rows": rows,
        }

    def iter_gaze_batches(
        self,
        parquet_path: Path,
        columns: Optional[list[str]] = None,
        batch_size: int = 10000,
    ) -> Iterator[pa.RecordBatch]:
        if not parquet_path.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Parquet file not found at '{parquet_path}'",
            )
        pf = pq.ParquetFile(parquet_path)
        for batch in pf.iter_batches(batch_size=batch_size, columns=columns):
            yield batch
