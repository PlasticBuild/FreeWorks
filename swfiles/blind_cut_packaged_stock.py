from __future__ import annotations

from importlib import resources

from .blind_cut_stock_layout import StockLayout, TOTAL_SIZE, load_layout

DEFAULT_STOCK_RESOURCE_PARTS = ("resources", "blind-cut-stock-v1.bin")
DEFAULT_STOCK_SHA256 = (
    "5b788efe8ccd1b45ef7aa7e1b61324676030af5493b79ce60f0c0b3988ab49bd"
)


class PackagedStockError(RuntimeError):
    """Raised when the packaged blind-cut stock resource is missing or unreadable."""


def read_default_stock_layout() -> StockLayout:
    if not __package__:
        raise PackagedStockError(
            "blind_cut_packaged_stock must be imported as part of a package"
        )

    rel_name = "/".join(DEFAULT_STOCK_RESOURCE_PARTS)
    try:
        traversable = resources.files(__package__).joinpath(
            *DEFAULT_STOCK_RESOURCE_PARTS
        )
        with traversable.open("rb") as fh:
            data = fh.read(TOTAL_SIZE + 1)
    except (FileNotFoundError, ModuleNotFoundError, NotADirectoryError) as exc:
        raise PackagedStockError(
            f"Missing packaged blind-cut stock resource {__package__}/{rel_name}"
        ) from exc
    except OSError as exc:
        raise PackagedStockError(
            f"Unreadable packaged blind-cut stock resource {__package__}/{rel_name}"
        ) from exc

    return load_layout(data, expected_sha256=DEFAULT_STOCK_SHA256)


