"""Which release a database came from, for those older than the upgrade's own notes."""

# The newest stable release whose migrations end at each revision, up to 5.5.2.
# Later releases note their version in the backup folder, so none is added here.
LAST_RELEASE_AT = {
    "0014_asset_files": "3.0.3",
    "0016_user_last_login_active": "3.1.0",
    "0018_firmware": "3.2.0",
    "0023_make_columns_non_nullable": "3.4.0",
    "0025_roms_hashes": "3.5.1",
    "0026_romuser_status_fields": "3.6.0",
    "0029_platforms_custom_name": "3.7.2",
    "0032_longer_fs_fields": "3.7.3",
    "0036_screenscraper_platforms_id": "3.8.3",
    "0038_add_ssid_to_sibling_roms": "3.9.0",
    "0040_migrate_assets_paths": "3.10.0",
    "0041_assets_t_thumb_cleanup": "3.10.3",
    "0045_roms_metadata_update": "4.0.1",
    "0048_sibling_roms_more_ids": "4.1.3",
    "0049_add_fs_size_bytes": "4.1.4",
    "0050_firmware_add_is_verified": "4.2.0",
    "0054_add_platform_metadata_slugs": "4.3.2",
    "0056_gamelist_xml": "4.4.1",
    "0058_roms_metadata_launchbox": "4.5.0",
    "0067_romfile_category_enum_cheat": "4.6.1",
    "0069_sibling_roms_fs_name": "4.7.0",
    "0072_client_tokens": "4.8.1",
    "0082_save_origin_device": "4.9.2",
    "0095_virtual_collections_source": "5.0.0",
    "0103_roms_facets_provider_ids": "5.1.0",
    "0107_roms_dedup_cover_index": "5.2.0",
    "0128_hltb_main_story_column": "5.3.1",
    "0153_play_permissions": "5.4.1",
    "0163_roms_widen_search_indexes": "5.5.1",
    "0164_player_count_unset": "5.5.2",
}


def last_release_at(revisions: set[str]) -> str | None:
    """The release to go back to for a database at `revisions`, when it is a known one."""
    return LAST_RELEASE_AT.get(next(iter(revisions))) if len(revisions) == 1 else None
