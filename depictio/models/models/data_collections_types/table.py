from typing import Any

from pydantic import BaseModel, field_validator, model_validator


class DCTableConfig(BaseModel):
    format: str
    polars_kwargs: dict[str, Any] = {}
    keep_columns: list[str] | None = []
    columns_description: dict[str, str] | None = {}
    # TODO: validate than the columns are in the dataframe

    class Config:
        extra = "forbid"  # Reject unexpected fields

    @field_validator("format")
    def validate_format(cls, v):
        allowed_values = ["csv", "tsv", "parquet", "feather", "xls", "xlsx"]
        if v.lower() not in allowed_values:
            raise ValueError(f"format must be one of {allowed_values}")

        return v.lower()

    @model_validator(mode="after")
    def validate_excel_sheet(self):
        """One sheet per collection: ``read_excel`` hands back a dict of frames otherwise.

        ``sheet_id=0`` (every sheet) and a list of ids or names return a
        ``{name: DataFrame}`` mapping, which no reader of a table collection
        expects. ``sheet_id`` counts from 1. An explicit ``None`` is polars' own
        default (the first sheet); naming a sheet both ways is refused, as
        ``read_excel`` refuses it.
        """
        if self.format not in ("xls", "xlsx"):
            return self
        sheet_id = self.polars_kwargs.get("sheet_id")
        sheet_name = self.polars_kwargs.get("sheet_name")
        if sheet_id is not None and (
            isinstance(sheet_id, bool) or not isinstance(sheet_id, int) or sheet_id < 1
        ):
            raise ValueError(
                "polars_kwargs.sheet_id must be a sheet number counted from 1: "
                "0 and lists read several sheets at once, a collection holds one."
            )
        if sheet_name is not None and (not isinstance(sheet_name, str) or not sheet_name.strip()):
            raise ValueError("polars_kwargs.sheet_name must be the name of one sheet.")
        if sheet_id is not None and sheet_name is not None:
            raise ValueError(
                "polars_kwargs takes sheet_name or sheet_id, not both: they name the same sheet."
            )
        return self

    # TODO : check that the columns to keep are in the dataframe
    # @field_validator("keep_columns")
    # def validate_keep_fields(cls, v):
    #     if v is not None:
    #         if not isinstance(v, list):
    #             raise ValidationError("keep_columns must be a list")
    #     return v

    # # TODO: check polars different arguments
    # @field_validator("polars_kwargs")
    # def validate_pandas_kwargs(cls, v):
