import pytest
from pydantic import ValidationError

from depictio.api.v1.configs.custom_logging import format_pydantic
from depictio.models.models.data_collections_types.table import DCTableConfig


class TestDCTableConfig:
    """Test suite for DCTableConfig model."""

    def test_valid_config_all_fields(self):
        """Test creating a valid DCTableConfig instance with all fields."""
        config = DCTableConfig(
            format="csv",
            polars_kwargs={"delimiter": ","},
            keep_columns=["col1", "col2"],
            columns_description={"col1": "Description of column 1"},
        )
        assert config.format == "csv"
        assert config.polars_kwargs == {"delimiter": ","}
        assert config.keep_columns == ["col1", "col2"]
        assert config.columns_description == {"col1": "Description of column 1"}

    def test_valid_config_minimal(self):
        """Test creating a valid DCTableConfig instance with minimal fields."""
        config = DCTableConfig(format="csv")
        print(format_pydantic(config))
        assert config.format == "csv"
        assert config.polars_kwargs == {}
        assert config.keep_columns == []
        assert config.columns_description == {}

    def test_format_validation_valid_formats(self):
        """Test format field validation with valid formats."""
        for fmt in ["csv", "tsv", "parquet", "feather", "xls", "xlsx"]:
            config = DCTableConfig(format=fmt)
            assert config.format == fmt

    def test_format_validation_invalid_format(self):
        """Test format field validation with invalid format."""
        with pytest.raises(ValidationError) as exc_info:
            DCTableConfig(format="json")
        assert "format must be one of" in str(exc_info.value)

    def test_format_validation_case_sensitivity(self):
        """Test that format validation is case sensitive."""
        config = DCTableConfig(format="CSV")
        assert config.format == "csv"

    @pytest.mark.parametrize("fmt", ["xls", "xlsx"])
    def test_a_workbook_table_reads_one_named_sheet(self, fmt):
        config = DCTableConfig(format=fmt, polars_kwargs={"sheet_name": "Countries"})
        assert config.polars_kwargs == {"sheet_name": "Countries"}
        assert DCTableConfig(format=fmt, polars_kwargs={"sheet_id": 2}).polars_kwargs == {
            "sheet_id": 2
        }

    @pytest.mark.parametrize(
        "kwargs",
        [
            # read_excel hands back {sheet name: frame} for these: no reader of a table takes it.
            {"sheet_id": 0},
            {"sheet_id": -1},
            {"sheet_id": [1, 2]},
            {"sheet_id": True},
            {"sheet_id": "1"},
            {"sheet_name": ["A", "B"]},
            {"sheet_name": ""},
            {"sheet_name": 3},
        ],
    )
    def test_a_workbook_table_refuses_several_sheets(self, kwargs):
        with pytest.raises(ValidationError) as exc_info:
            DCTableConfig(format="xlsx", polars_kwargs=kwargs)
        assert "sheet_" in str(exc_info.value)

    @pytest.mark.parametrize("kwargs", [{"sheet_name": None}, {"sheet_id": None}])
    def test_an_explicit_none_is_the_first_sheet(self, kwargs):
        # read_excel's own default: a config spelling it out stays valid.
        assert DCTableConfig(format="xlsx", polars_kwargs=kwargs).polars_kwargs == kwargs

    def test_a_sheet_named_both_ways_is_refused(self):
        # read_excel raises "cannot specify both" at ingestion; the config says so first.
        with pytest.raises(ValidationError, match="not both"):
            DCTableConfig(format="xlsx", polars_kwargs={"sheet_id": 2, "sheet_name": "Funders"})

    def test_sheet_keys_are_left_alone_on_other_formats(self):
        # Their reader is not read_excel; the guard is for workbooks only.
        assert DCTableConfig(format="csv", polars_kwargs={"sheet_id": 0}).polars_kwargs == {
            "sheet_id": 0
        }

    def test_polars_kwargs_valid_dictionary(self):
        """Test polars_kwargs field validation with valid dictionary."""
        config = DCTableConfig(format="csv", polars_kwargs={"delimiter": ","})
        assert config.polars_kwargs == {"delimiter": ","}

    def test_polars_kwargs_empty_dictionary(self):
        """Test polars_kwargs field validation with empty dictionary."""
        config = DCTableConfig(format="csv", polars_kwargs={})
        assert config.polars_kwargs == {}

    def test_polars_kwargs_invalid_value(self):
        """Test polars_kwargs field validation with invalid value."""
        with pytest.raises(Exception, match="Input should be a valid dictionary"):
            DCTableConfig(format="csv", polars_kwargs="not a dict")  # type: ignore[invalid-argument-type]

    def test_keep_columns_valid_list(self):
        """Test keep_columns field validation with valid list."""
        config = DCTableConfig(format="csv", keep_columns=["col1", "col2"])
        assert config.keep_columns == ["col1", "col2"]

    def test_keep_columns_empty_list(self):
        """Test keep_columns field validation with empty list."""
        config = DCTableConfig(format="csv", keep_columns=[])
        assert config.keep_columns == []

    def test_keep_columns_invalid_value(self):
        """Test keep_columns field validation with invalid value."""
        with pytest.raises(Exception, match="Input should be a valid list"):
            DCTableConfig(format="csv", keep_columns="not a list")  # type: ignore[invalid-argument-type]

    def test_columns_description_valid_dictionary(self):
        """Test columns_description field with valid dictionary."""
        config = DCTableConfig(
            format="csv",
            columns_description={"col1": "description", "col2": "another description"},
        )
        assert config.columns_description == {
            "col1": "description",
            "col2": "another description",
        }

    def test_columns_description_none_value(self):
        """Test columns_description field with None value."""
        config = DCTableConfig(format="csv")
        assert config.columns_description == {}

    def test_columns_description_empty_dictionary(self):
        """Test columns_description field with empty dictionary."""
        config = DCTableConfig(format="csv", columns_description={})
        assert config.columns_description == {}

    def test_extra_fields_forbidden(self):
        """Test that extra fields are not allowed."""
        with pytest.raises(ValidationError) as exc_info:
            DCTableConfig(format="csv", extra_field="should not work")  # type: ignore[unknown-argument]
        assert "extra" in str(exc_info.value) or "unexpected" in str(exc_info.value)

    def test_optional_fields_default_values(self):
        """Test that optional fields use default values."""
        config = DCTableConfig(format="csv")
        assert config.polars_kwargs == {}
        assert config.keep_columns == []
        assert config.columns_description == {}
