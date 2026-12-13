import json
from pathlib import Path
from typing import Any, Final

from config import METADATA_DUMPS_PATH
from handler.lookup.dump_store import DumpStore
from logger.logger import log
from tasks.registry import UPDATE_SWITCH_TITLEDB_SPEC
from tasks.tasks import RemoteFilePullTask
from utils.context import initialize_context

from . import UpdateStats

PROGRESS_INTERVAL: Final = 2000

SWITCH_TITLEDB_TABLE: Final = "titles"
SWITCH_PRODUCT_ID_TABLE: Final = "product_ids"
SWITCH_TITLEDB_STORE: Final = DumpStore(
    Path(METADATA_DUMPS_PATH),
    "switch_titledb",
    "v1",
    (SWITCH_TITLEDB_TABLE, SWITCH_PRODUCT_ID_TABLE),
    required_table=SWITCH_TITLEDB_TABLE,
)


class UpdateSwitchTitleDBTask(RemoteFilePullTask):
    def __init__(self) -> None:
        super().__init__(
            UPDATE_SWITCH_TITLEDB_SPEC,
            url="https://raw.githubusercontent.com/blawar/titledb/master/US.en.json",
        )

    @initialize_context()
    async def run(self) -> dict[str, Any]:
        update_stats = UpdateStats()

        content = await super().run()

        index_json = json.loads(content)
        relevant_data = {k: v for k, v in index_json.items() if k and v}
        update_stats.update(processed=0, total=len(relevant_data))

        with SWITCH_TITLEDB_STORE.build() as writer:
            for processed_items, (title_id, entry) in enumerate(
                relevant_data.items(), start=1
            ):
                writer.put(SWITCH_TITLEDB_TABLE, title_id, entry)
                # Maps to the title id rather than to a second copy of the entry.
                if entry.get("id"):
                    writer.put(SWITCH_PRODUCT_ID_TABLE, entry["id"], title_id)

                if processed_items % PROGRESS_INTERVAL == 0:
                    update_stats.update(processed=processed_items)

        update_stats.update(processed=len(relevant_data))
        log.info("Scheduled switch titledb update completed!")

        return update_stats.to_dict()


update_switch_titledb_task = UpdateSwitchTitleDBTask()

TITLEDB_REGION_LANG_MAP: Final = {
    "BG": ["en"],
    "BR": ["en", "pt"],
    "CH": ["fr", "de", "it"],
    "CY": ["en"],
    "EE": ["en"],
    "HR": ["en"],
    "IE": ["en"],
    "LT": ["en"],
    "LU": ["fr", "de"],
    "LV": ["en"],
    "MT": ["en"],
    "RO": ["en"],
    "SI": ["en"],
    "SK": ["en"],
    "CO": ["en", "es"],
    "AR": ["en", "es"],
    "CL": ["en", "es"],
    "PE": ["en", "es"],
    "KR": ["ko"],
    "HK": ["zh"],
    "CN": ["zh"],
    "NZ": ["en"],
    "AT": ["de"],
    "BE": ["fr", "nl"],
    "CZ": ["en"],
    "DK": ["en"],
    "ES": ["es"],
    "FI": ["en"],
    "GR": ["en"],
    "HU": ["en"],
    "NL": ["nl"],
    "NO": ["en"],
    "PL": ["en"],
    "PT": ["pt"],
    "RU": ["ru"],
    "ZA": ["en"],
    "SE": ["en"],
    "MX": ["en", "es"],
    "IT": ["it"],
    "CA": ["en", "fr"],
    "FR": ["fr"],
    "DE": ["de"],
    "JP": ["ja"],
    "AU": ["en"],
    "GB": ["en"],
    "US": ["en", "es"],
}

TITLEDB_REGION_LIST: Final = list(TITLEDB_REGION_LANG_MAP.keys())
TITLEDB_LANGUAGE_LIST: Final = list(
    set(lang for sublist in TITLEDB_REGION_LANG_MAP.values() for lang in sublist)
)
