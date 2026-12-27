CREATE TABLE permission_groups (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    name VARCHAR(255) NOT NULL,
    description VARCHAR(1000) DEFAULT '' NOT NULL,
    is_default BOOLEAN DEFAULT 0 NOT NULL,
    system_key VARCHAR(16),
    color VARCHAR(9),
    age_limit INTEGER,
    hide_unrated_roms BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL
);

CREATE UNIQUE INDEX ix_permission_groups_name ON permission_groups (name);

CREATE UNIQUE INDEX ix_permission_groups_system_key ON permission_groups (system_key);

CREATE INDEX ix_permission_groups_is_default ON permission_groups (is_default);

CREATE TABLE platforms (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    igdb_id INTEGER,
    sgdb_id INTEGER,
    moby_id INTEGER,
    ss_id INTEGER,
    ra_id INTEGER,
    launchbox_id INTEGER,
    hasheous_id INTEGER,
    tgdb_id INTEGER,
    flashpoint_id INTEGER,
    igdb_slug VARCHAR(100),
    moby_slug VARCHAR(100),
    hltb_slug VARCHAR(100),
    libretro_slug VARCHAR(100),
    slug VARCHAR(100) NOT NULL,
    fs_slug VARCHAR(100) NOT NULL,
    name VARCHAR(400) NOT NULL,
    custom_name VARCHAR(400),
    description TEXT,
    category VARCHAR(100),
    generation INTEGER,
    first_release_year INTEGER,
    family_name VARCHAR(1000),
    family_slug VARCHAR(1000),
    url VARCHAR(1000),
    url_logo VARCHAR(1000),
    aspect_ratio VARCHAR(10) DEFAULT '2 / 3' NOT NULL,
    temp_old_slug VARCHAR(100),
    missing_from_fs BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL
);

CREATE INDEX ix_platforms_updated_at ON platforms (updated_at);

CREATE TABLE firmware (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    platform_id INTEGER NOT NULL,
    file_name VARCHAR(450) NOT NULL,
    file_name_no_tags VARCHAR(450) NOT NULL,
    file_name_no_ext VARCHAR(450) NOT NULL,
    file_extension VARCHAR(100) NOT NULL,
    file_path VARCHAR(1000) NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    crc_hash VARCHAR(100) NOT NULL,
    md5_hash VARCHAR(100) NOT NULL,
    sha1_hash VARCHAR(100) NOT NULL,
    is_verified BOOLEAN NOT NULL,
    missing_from_fs BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(platform_id) REFERENCES platforms (id) ON DELETE CASCADE
);

CREATE TABLE permission_group_grants (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    entity VARCHAR(20) NOT NULL,
    action VARCHAR(10) NOT NULL,
    own_only BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(group_id) REFERENCES permission_groups (id) ON DELETE CASCADE,
    CONSTRAINT uq_group_grant UNIQUE (group_id, entity, action)
);

CREATE INDEX ix_permission_group_grants_group_id ON permission_group_grants (group_id);

CREATE TABLE roms (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    igdb_id INTEGER,
    sgdb_id INTEGER,
    moby_id INTEGER,
    ss_id INTEGER,
    ra_id INTEGER,
    launchbox_id INTEGER,
    hasheous_id INTEGER,
    tgdb_id INTEGER,
    flashpoint_id VARCHAR(100),
    hltb_id INTEGER,
    demozoo_id INTEGER,
    pouet_id INTEGER,
    csdb_id INTEGER,
    steam_id INTEGER,
    gog_id INTEGER,
    arcadedb_id VARCHAR(32),
    gamelist_id VARCHAR(100),
    libretro_id VARCHAR(64),
    fs_name VARCHAR(450) NOT NULL,
    fs_name_no_tags VARCHAR(450) NOT NULL,
    fs_name_no_ext VARCHAR(450) NOT NULL,
    fs_extension VARCHAR(100) NOT NULL,
    fs_path VARCHAR(1000) NOT NULL,
    full_path_hash VARCHAR(64) NOT NULL,
    fs_size_bytes INTEGER NOT NULL,
    name VARCHAR(350),
    name_sort_key VARCHAR(500),
    name_sort_key_custom BOOLEAN DEFAULT 0 NOT NULL,
    slug VARCHAR(400),
    summary TEXT,
    igdb_metadata JSON,
    moby_metadata JSON,
    ss_metadata JSON,
    ra_metadata JSON,
    launchbox_metadata JSON,
    hasheous_metadata JSON,
    flashpoint_metadata JSON,
    hltb_metadata JSON,
    demozoo_metadata JSON,
    pouet_metadata JSON,
    csdb_metadata JSON,
    steam_metadata JSON,
    gog_metadata JSON,
    arcadedb_metadata JSON,
    gamelist_metadata JSON,
    manual_metadata JSON,
    generated_first_release_date BIGINT GENERATED ALWAYS AS (CASE WHEN (CAST(json_extract(manual_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(manual_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(manual_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(manual_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1 WHEN (CAST(json_extract(igdb_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(igdb_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(igdb_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(igdb_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(ss_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(ss_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(ss_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(ss_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(ra_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(ra_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(ra_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(ra_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(launchbox_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(launchbox_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(launchbox_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(launchbox_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(flashpoint_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(flashpoint_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(flashpoint_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(flashpoint_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]' AND datetime(substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 1, 4) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 5, 2) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 7, 2) || ' ' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 10, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 12, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 14, 2)) = substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 1, 4) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 5, 2) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 7, 2) || ' ' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 10, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 12, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 14, 2) THEN CAST(strftime('%s', substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 1, 4) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 5, 2) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 7, 2) || ' ' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 10, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 12, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 14, 2)) AS INTEGER) * 1000 WHEN (CAST(json_extract(steam_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(steam_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(steam_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(steam_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(gog_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gog_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(gog_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(gog_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(arcadedb_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(arcadedb_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(arcadedb_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(arcadedb_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 END) STORED,
    generated_average_rating FLOAT GENERATED ALWAYS AS (ROUND(CASE WHEN ((CASE WHEN (CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) AS REAL), 2) * 10 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) AS REAL), 2) * 10 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) AS REAL), 2) * 20 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) AS REAL), 2) * 100 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL) THEN (COALESCE(CASE WHEN (CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) AS REAL), 2) * 10 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) AS REAL), 2) * 10 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) AS REAL), 2) * 20 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) AS REAL), 2) * 100 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END, 0)) / (CASE WHEN (CASE WHEN (CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) AS REAL), 2) * 10 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) AS REAL), 2) * 10 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) AS REAL), 2) * 20 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) AS REAL), 2) * 100 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL THEN 1 ELSE 0 END) ELSE NULL END, 6)) STORED,
    generated_player_count VARCHAR(100) GENERATED ALWAYS AS (COALESCE(NULLIF(NULLIF(NULLIF(CAST(json_extract(manual_metadata, '$.player_count') AS TEXT), ''), 'null'), '1'), NULLIF(NULLIF(NULLIF(CAST(json_extract(ss_metadata, '$.player_count') AS TEXT), ''), 'null'), '1'), NULLIF(NULLIF(NULLIF(CAST(json_extract(igdb_metadata, '$.player_count') AS TEXT), ''), 'null'), '1'), NULLIF(NULLIF(NULLIF(CAST(json_extract(gamelist_metadata, '$.player_count') AS TEXT), ''), 'null'), '1'), NULLIF(NULLIF(NULLIF(CAST(json_extract(arcadedb_metadata, '$.player_count') AS TEXT), ''), 'null'), '1'), NULLIF(NULLIF(CAST(json_extract(manual_metadata, '$.player_count') AS TEXT), ''), 'null'), NULLIF(NULLIF(CAST(json_extract(ss_metadata, '$.player_count') AS TEXT), ''), 'null'), NULLIF(NULLIF(CAST(json_extract(igdb_metadata, '$.player_count') AS TEXT), ''), 'null'), NULLIF(NULLIF(CAST(json_extract(gamelist_metadata, '$.player_count') AS TEXT), ''), 'null'), NULLIF(NULLIF(CAST(json_extract(arcadedb_metadata, '$.player_count') AS TEXT), ''), 'null'))) STORED,
    generated_hltb_main_story BIGINT GENERATED ALWAYS AS (CASE WHEN (CAST(json_extract(hltb_metadata, '$.main_story') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(hltb_metadata, '$.main_story') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(hltb_metadata, '$.main_story') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(hltb_metadata, '$.main_story') AS TEXT) AS INTEGER) END) STORED,
    generated_first_release_date_unset BOOLEAN GENERATED ALWAYS AS ((CASE WHEN (CAST(json_extract(manual_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(manual_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(manual_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(manual_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1 WHEN (CAST(json_extract(igdb_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(igdb_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(igdb_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(igdb_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(ss_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(ss_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(ss_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(ss_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(ra_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(ra_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(ra_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(ra_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(launchbox_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(launchbox_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(launchbox_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(launchbox_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(flashpoint_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(flashpoint_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(flashpoint_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(flashpoint_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]' AND datetime(substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 1, 4) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 5, 2) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 7, 2) || ' ' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 10, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 12, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 14, 2)) = substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 1, 4) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 5, 2) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 7, 2) || ' ' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 10, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 12, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 14, 2) THEN CAST(strftime('%s', substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 1, 4) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 5, 2) || '-' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 7, 2) || ' ' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 10, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 12, 2) || ':' || substr(CAST(json_extract(gamelist_metadata, '$.first_release_date') AS TEXT), 14, 2)) AS INTEGER) * 1000 WHEN (CAST(json_extract(steam_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(steam_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(steam_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(steam_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(gog_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gog_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(gog_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(gog_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 WHEN (CAST(json_extract(arcadedb_metadata, '$.first_release_date') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(arcadedb_metadata, '$.first_release_date') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(arcadedb_metadata, '$.first_release_date') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(arcadedb_metadata, '$.first_release_date') AS TEXT) AS INTEGER) * 1000 END) IS NULL) STORED,
    generated_average_rating_unset BOOLEAN GENERATED ALWAYS AS ((ROUND(CASE WHEN ((CASE WHEN (CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) AS REAL), 2) * 10 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) AS REAL), 2) * 10 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) AS REAL), 2) * 20 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) AS REAL), 2) * 100 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL OR (CASE WHEN (CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL) THEN (COALESCE(CASE WHEN (CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) AS REAL), 2) * 10 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) AS REAL), 2) * 10 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) AS REAL), 2) * 20 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) AS REAL), 2) * 100 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END, 0) + COALESCE(CASE WHEN (CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END, 0)) / (CASE WHEN (CASE WHEN (CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(igdb_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(moby_metadata, '$.moby_score') AS TEXT) AS REAL), 2) * 10 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(ss_metadata, '$.ss_score') AS TEXT) AS REAL), 2) * 10 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(launchbox_metadata, '$.community_rating') AS TEXT) AS REAL), 2) * 20 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gamelist_metadata, '$.rating') AS TEXT) AS REAL), 2) * 100 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(steam_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN (CASE WHEN (CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*[^0-9.]*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.*.*' AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT GLOB '*.') AND CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN ROUND(CAST(CAST(json_extract(gog_metadata, '$.total_rating') AS TEXT) AS REAL), 2) * 1 END) IS NOT NULL THEN 1 ELSE 0 END) ELSE NULL END, 6)) IS NULL) STORED,
    generated_hltb_main_story_unset BOOLEAN GENERATED ALWAYS AS ((CASE WHEN (CAST(json_extract(hltb_metadata, '$.main_story') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(hltb_metadata, '$.main_story') AS TEXT) NOT GLOB '*[^0-9]*') AND CAST(json_extract(hltb_metadata, '$.main_story') AS TEXT) NOT IN ('null', 'None', '0', '0.0') THEN CAST(CAST(json_extract(hltb_metadata, '$.main_story') AS TEXT) AS INTEGER) END) IS NULL) STORED,
    path_cover_s TEXT,
    path_cover_l TEXT,
    url_cover TEXT,
    path_manual TEXT,
    url_manual TEXT,
    path_screenshots JSON DEFAULT (json_array()),
    url_screenshots JSON DEFAULT (json_array()),
    locked_fields JSON,
    revision VARCHAR(100),
    version VARCHAR(100),
    regions JSON,
    languages JSON,
    tags JSON,
    release_types JSON,
    generated_primary_region VARCHAR(50) GENERATED ALWAYS AS (substr(json_extract(regions, '$[0]'), 1, 50)) STORED,
    search_titles TEXT,
    min_age INTEGER,
    crc_hash VARCHAR(100),
    md5_hash VARCHAR(100),
    sha1_hash VARCHAR(100),
    ra_hash VARCHAR(100),
    title_id VARCHAR(100),
    save_target VARCHAR(100),
    save_target_layout VARCHAR(13),
    missing_from_fs BOOLEAN DEFAULT 0 NOT NULL,
    is_physical BOOLEAN DEFAULT 0 NOT NULL,
    upc VARCHAR(64),
    is_metadata_only BOOLEAN DEFAULT 0 NOT NULL,
    platform_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    generated_genres JSON GENERATED ALWAYS AS (COALESCE(CASE WHEN json_array_length(manual_metadata, '$.genres') > 0 THEN json_extract(manual_metadata, '$.genres') END, CASE WHEN json_array_length(igdb_metadata, '$.genres') > 0 THEN json_extract(igdb_metadata, '$.genres') END, CASE WHEN json_array_length(moby_metadata, '$.genres') > 0 THEN json_extract(moby_metadata, '$.genres') END, CASE WHEN json_array_length(ss_metadata, '$.genres') > 0 THEN json_extract(ss_metadata, '$.genres') END, CASE WHEN json_array_length(launchbox_metadata, '$.genres') > 0 THEN json_extract(launchbox_metadata, '$.genres') END, CASE WHEN json_array_length(ra_metadata, '$.genres') > 0 THEN json_extract(ra_metadata, '$.genres') END, CASE WHEN json_array_length(flashpoint_metadata, '$.genres') > 0 THEN json_extract(flashpoint_metadata, '$.genres') END, CASE WHEN json_array_length(gamelist_metadata, '$.genres') > 0 THEN json_extract(gamelist_metadata, '$.genres') END, CASE WHEN json_array_length(steam_metadata, '$.genres') > 0 THEN json_extract(steam_metadata, '$.genres') END, CASE WHEN json_array_length(gog_metadata, '$.genres') > 0 THEN json_extract(gog_metadata, '$.genres') END, CASE WHEN json_array_length(arcadedb_metadata, '$.genres') > 0 THEN json_extract(arcadedb_metadata, '$.genres') END, json_array())) STORED,
    generated_companies JSON GENERATED ALWAYS AS (COALESCE(CASE WHEN json_array_length(manual_metadata, '$.companies') > 0 THEN json_extract(manual_metadata, '$.companies') END, CASE WHEN json_array_length(igdb_metadata, '$.companies') > 0 THEN json_extract(igdb_metadata, '$.companies') END, CASE WHEN json_array_length(ss_metadata, '$.companies') > 0 THEN json_extract(ss_metadata, '$.companies') END, CASE WHEN json_array_length(ra_metadata, '$.companies') > 0 THEN json_extract(ra_metadata, '$.companies') END, CASE WHEN json_array_length(launchbox_metadata, '$.companies') > 0 THEN json_extract(launchbox_metadata, '$.companies') END, CASE WHEN json_array_length(flashpoint_metadata, '$.companies') > 0 THEN json_extract(flashpoint_metadata, '$.companies') END, CASE WHEN json_array_length(gamelist_metadata, '$.companies') > 0 THEN json_extract(gamelist_metadata, '$.companies') END, CASE WHEN json_array_length(steam_metadata, '$.companies') > 0 THEN json_extract(steam_metadata, '$.companies') END, CASE WHEN json_array_length(gog_metadata, '$.companies') > 0 THEN json_extract(gog_metadata, '$.companies') END, CASE WHEN json_array_length(arcadedb_metadata, '$.companies') > 0 THEN json_extract(arcadedb_metadata, '$.companies') END, json_array())) STORED,
    generated_game_modes JSON GENERATED ALWAYS AS (COALESCE(CASE WHEN json_array_length(manual_metadata, '$.game_modes') > 0 THEN json_extract(manual_metadata, '$.game_modes') END, CASE WHEN json_array_length(igdb_metadata, '$.game_modes') > 0 THEN json_extract(igdb_metadata, '$.game_modes') END, CASE WHEN json_array_length(ss_metadata, '$.game_modes') > 0 THEN json_extract(ss_metadata, '$.game_modes') END, CASE WHEN json_array_length(flashpoint_metadata, '$.game_modes') > 0 THEN json_extract(flashpoint_metadata, '$.game_modes') END, CASE WHEN json_array_length(steam_metadata, '$.game_modes') > 0 THEN json_extract(steam_metadata, '$.game_modes') END, CASE WHEN json_array_length(gog_metadata, '$.game_modes') > 0 THEN json_extract(gog_metadata, '$.game_modes') END, json_array())) STORED,
    generated_publishers JSON GENERATED ALWAYS AS (COALESCE(CASE WHEN json_array_length(manual_metadata, '$.publishers') > 0 THEN json_extract(manual_metadata, '$.publishers') END, CASE WHEN json_array_length(igdb_metadata, '$.publishers') > 0 THEN json_extract(igdb_metadata, '$.publishers') END, CASE WHEN json_array_length(ss_metadata, '$.publishers') > 0 THEN json_extract(ss_metadata, '$.publishers') END, CASE WHEN json_array_length(ra_metadata, '$.publishers') > 0 THEN json_extract(ra_metadata, '$.publishers') END, CASE WHEN json_array_length(launchbox_metadata, '$.publishers') > 0 THEN json_extract(launchbox_metadata, '$.publishers') END, CASE WHEN json_array_length(flashpoint_metadata, '$.publishers') > 0 THEN json_extract(flashpoint_metadata, '$.publishers') END, CASE WHEN json_array_length(gamelist_metadata, '$.publishers') > 0 THEN json_extract(gamelist_metadata, '$.publishers') END, CASE WHEN json_array_length(steam_metadata, '$.publishers') > 0 THEN json_extract(steam_metadata, '$.publishers') END, CASE WHEN json_array_length(gog_metadata, '$.publishers') > 0 THEN json_extract(gog_metadata, '$.publishers') END, json_array())) STORED,
    generated_developers JSON GENERATED ALWAYS AS (COALESCE(CASE WHEN json_array_length(manual_metadata, '$.developers') > 0 THEN json_extract(manual_metadata, '$.developers') END, CASE WHEN json_array_length(igdb_metadata, '$.developers') > 0 THEN json_extract(igdb_metadata, '$.developers') END, CASE WHEN json_array_length(ss_metadata, '$.developers') > 0 THEN json_extract(ss_metadata, '$.developers') END, CASE WHEN json_array_length(ra_metadata, '$.developers') > 0 THEN json_extract(ra_metadata, '$.developers') END, CASE WHEN json_array_length(launchbox_metadata, '$.developers') > 0 THEN json_extract(launchbox_metadata, '$.developers') END, CASE WHEN json_array_length(flashpoint_metadata, '$.developers') > 0 THEN json_extract(flashpoint_metadata, '$.developers') END, CASE WHEN json_array_length(gamelist_metadata, '$.developers') > 0 THEN json_extract(gamelist_metadata, '$.developers') END, CASE WHEN json_array_length(steam_metadata, '$.developers') > 0 THEN json_extract(steam_metadata, '$.developers') END, CASE WHEN json_array_length(gog_metadata, '$.developers') > 0 THEN json_extract(gog_metadata, '$.developers') END, json_array())) STORED,
    generated_keywords JSON GENERATED ALWAYS AS (COALESCE(CASE WHEN json_array_length(manual_metadata, '$.keywords') > 0 THEN json_extract(manual_metadata, '$.keywords') END, CASE WHEN json_array_length(igdb_metadata, '$.keywords') > 0 THEN json_extract(igdb_metadata, '$.keywords') END, json_array())) STORED,
    generated_themes JSON GENERATED ALWAYS AS (COALESCE(CASE WHEN json_array_length(manual_metadata, '$.themes') > 0 THEN json_extract(manual_metadata, '$.themes') END, CASE WHEN json_array_length(igdb_metadata, '$.themes') > 0 THEN json_extract(igdb_metadata, '$.themes') END, json_array())) STORED,
    generated_player_perspectives JSON GENERATED ALWAYS AS (COALESCE(CASE WHEN json_array_length(manual_metadata, '$.player_perspectives') > 0 THEN json_extract(manual_metadata, '$.player_perspectives') END, CASE WHEN json_array_length(igdb_metadata, '$.player_perspectives') > 0 THEN json_extract(igdb_metadata, '$.player_perspectives') END, json_array())) STORED,
    generated_franchises JSON GENERATED ALWAYS AS (COALESCE(CASE WHEN json_array_length(manual_metadata, '$.franchises') > 0 THEN json_extract(manual_metadata, '$.franchises') END, CASE WHEN json_array_length(igdb_metadata, '$.franchises') > 0 THEN json_extract(igdb_metadata, '$.franchises') END, CASE WHEN json_array_length(ss_metadata, '$.franchises') > 0 THEN json_extract(ss_metadata, '$.franchises') END, CASE WHEN json_array_length(flashpoint_metadata, '$.franchises') > 0 THEN json_extract(flashpoint_metadata, '$.franchises') END, CASE WHEN json_array_length(gamelist_metadata, '$.franchises') > 0 THEN json_extract(gamelist_metadata, '$.franchises') END, CASE WHEN json_array_length(gog_metadata, '$.franchises') > 0 THEN json_extract(gog_metadata, '$.franchises') END, CASE WHEN json_array_length(arcadedb_metadata, '$.franchises') > 0 THEN json_extract(arcadedb_metadata, '$.franchises') END, json_array())) STORED,
    generated_collections JSON GENERATED ALWAYS AS (COALESCE(json_extract(igdb_metadata, '$.collections'), json_array())) STORED,
    generated_rating_count BIGINT GENERATED ALWAYS AS (COALESCE(CASE WHEN (CAST(json_extract(manual_metadata, '$.total_rating_count') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(manual_metadata, '$.total_rating_count') AS TEXT) NOT GLOB '*[^0-9]*') THEN CAST(CAST(json_extract(manual_metadata, '$.total_rating_count') AS TEXT) AS INTEGER) END, CASE WHEN (CAST(json_extract(igdb_metadata, '$.total_rating_count') AS TEXT) GLOB '[0-9]*' AND CAST(json_extract(igdb_metadata, '$.total_rating_count') AS TEXT) NOT GLOB '*[^0-9]*') THEN CAST(CAST(json_extract(igdb_metadata, '$.total_rating_count') AS TEXT) AS INTEGER) END, 0)) STORED,
    FOREIGN KEY(platform_id) REFERENCES platforms (id) ON DELETE CASCADE
);

CREATE INDEX idx_roms_generated_first_release_date ON roms (generated_first_release_date, id, name_sort_key);

CREATE INDEX idx_roms_sha1_hash ON roms (sha1_hash);

CREATE INDEX idx_roms_steam_id ON roms (steam_id);

CREATE INDEX idx_roms_crc_hash ON roms (crc_hash);

CREATE INDEX idx_roms_name_sort_key ON roms (name_sort_key, id, platform_id, generated_average_rating, generated_first_release_date, generated_hltb_main_story);

CREATE INDEX idx_roms_pouet_id ON roms (pouet_id);

CREATE INDEX idx_roms_sgdb_id ON roms (sgdb_id);

CREATE INDEX idx_roms_title_id ON roms (title_id);

CREATE INDEX idx_roms_moby_id ON roms (moby_id);

CREATE UNIQUE INDEX idx_roms_platform_id_full_path_hash ON roms (platform_id, full_path_hash);

CREATE INDEX idx_roms_generated_hltb_main_story_sort ON roms (generated_hltb_main_story_unset, generated_hltb_main_story, id);

CREATE INDEX idx_roms_libretro_id ON roms (libretro_id);

CREATE INDEX idx_roms_created_at_sorted ON roms (created_at, id);

CREATE INDEX idx_roms_gog_id ON roms (gog_id);

CREATE INDEX idx_roms_generated_average_rating_sort ON roms (generated_average_rating_unset, generated_average_rating, id);

CREATE INDEX idx_roms_ra_hash ON roms (ra_hash);

CREATE INDEX idx_roms_launchbox_id ON roms (launchbox_id);

CREATE INDEX idx_roms_hltb_main_story ON roms (generated_hltb_main_story, id, name_sort_key);

CREATE INDEX idx_roms_tgdb_id ON roms (tgdb_id);

CREATE INDEX idx_roms_csdb_id ON roms (csdb_id);

CREATE INDEX idx_roms_name ON roms (name);

CREATE INDEX idx_roms_generated_player_count ON roms (generated_player_count);

CREATE INDEX idx_roms_platform_fs_size ON roms (platform_id, fs_size_bytes);

CREATE INDEX idx_roms_ss_id ON roms (ss_id);

CREATE INDEX idx_roms_platform_id_fs_name ON roms (platform_id, fs_name);

CREATE INDEX idx_roms_platform_id_sorted ON roms (platform_id, id);

CREATE INDEX idx_roms_gamelist_id ON roms (gamelist_id);

CREATE INDEX idx_roms_missing_from_fs ON roms (missing_from_fs, name_sort_key);

CREATE INDEX idx_roms_hasheous_id ON roms (hasheous_id);

CREATE INDEX idx_roms_md5_hash ON roms (md5_hash);

CREATE INDEX idx_roms_generated_first_release_date_sort ON roms (generated_first_release_date_unset, generated_first_release_date, id);

CREATE INDEX ix_roms_updated_at ON roms (updated_at);

CREATE INDEX idx_roms_generated_average_rating ON roms (generated_average_rating, id, name_sort_key);

CREATE INDEX idx_roms_sibling_cover ON roms (platform_id, igdb_id, moby_id, ss_id, launchbox_id, ra_id, hasheous_id, tgdb_id, flashpoint_id, steam_id, fs_name_no_ext, generated_primary_region, id, generated_average_rating, generated_first_release_date, generated_hltb_main_story);

CREATE INDEX idx_roms_demozoo_id ON roms (demozoo_id);

CREATE INDEX idx_roms_flashpoint_id ON roms (flashpoint_id);

CREATE INDEX idx_roms_is_physical ON roms (is_physical, name_sort_key, id);

CREATE INDEX idx_roms_fs_name_no_ext ON roms (fs_name_no_ext);

CREATE INDEX idx_roms_igdb_id ON roms (igdb_id);

CREATE INDEX idx_roms_ra_id ON roms (ra_id, id, name_sort_key);

CREATE INDEX idx_roms_hltb_id ON roms (hltb_id);

CREATE INDEX idx_roms_arcadedb_id ON roms (arcadedb_id);

CREATE INDEX idx_roms_fs_size_bytes_sorted ON roms (fs_size_bytes, id);

CREATE INDEX idx_roms_platform_name_sort_key ON roms (platform_id, name_sort_key, id, generated_average_rating, generated_first_release_date, generated_hltb_main_story);

CREATE INDEX idx_roms_platform_min_age ON roms (platform_id, min_age, fs_size_bytes);

CREATE TABLE users (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    username VARCHAR(255) NOT NULL,
    hashed_password VARCHAR(255),
    email VARCHAR(255),
    oidc_issuer VARCHAR(255),
    oidc_sub VARCHAR(255),
    enabled BOOLEAN NOT NULL,
    role VARCHAR(20) NOT NULL,
    permission_group_id INTEGER,
    age_limit INTEGER,
    hide_unrated_roms BOOLEAN,
    avatar_path VARCHAR(255) NOT NULL,
    last_login TIMESTAMP,
    last_active TIMESTAMP,
    ra_username VARCHAR(255),
    ra_login_sealed TEXT,
    ra_progression JSON,
    steam_id VARCHAR(20),
    steam_persona_name VARCHAR(255),
    steam_progression JSON,
    ui_settings JSON,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(permission_group_id) REFERENCES permission_groups (id) ON DELETE SET NULL
);

CREATE UNIQUE INDEX ix_users_oidc_identity ON users (oidc_issuer, oidc_sub);

CREATE INDEX ix_users_permission_group_id ON users (permission_group_id);

CREATE UNIQUE INDEX ix_users_username ON users (username);

CREATE UNIQUE INDEX ix_users_email ON users (email);

CREATE TABLE audit_events (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    occurred_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    actor_kind VARCHAR(16) NOT NULL,
    actor_id INTEGER,
    actor_name VARCHAR(255),
    action VARCHAR(64) NOT NULL,
    target_type VARCHAR(32),
    target_id VARCHAR(255),
    target_name VARCHAR(255),
    ip_address VARCHAR(45),
    device_id VARCHAR(255),
    data JSON NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(actor_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE INDEX ix_audit_events_actor_occurred ON audit_events (actor_id, occurred_at);

CREATE INDEX ix_audit_events_occurred_at ON audit_events (occurred_at);

CREATE INDEX ix_audit_events_action_occurred ON audit_events (action, occurred_at);

CREATE INDEX ix_audit_events_target ON audit_events (target_type, target_id, occurred_at);

CREATE TABLE channels (
    id CHAR(32) NOT NULL,
    user_id INTEGER NOT NULL,
    rom_id INTEGER,
    platform_id INTEGER,
    target_file_hash VARCHAR(100),
    target_file_name VARCHAR(450) NOT NULL,
    target_file_size INTEGER NOT NULL,
    label VARCHAR(255) NOT NULL,
    current_snapshot_id INTEGER,
    is_hardcore BOOLEAN DEFAULT 0 NOT NULL,
    is_public BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(platform_id) REFERENCES platforms (id) ON DELETE SET NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT fk_channels_current_snapshot_id FOREIGN KEY(current_snapshot_id) REFERENCES snapshots (id) ON DELETE SET NULL,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE SET NULL
);

CREATE INDEX ix_channels_user_rom ON channels (user_id, rom_id);

CREATE INDEX ix_channels_platform_file_hash ON channels (platform_id, target_file_hash);

CREATE INDEX ix_channels_rom_id ON channels (rom_id);

CREATE INDEX ix_channels_current_snapshot_id ON channels (current_snapshot_id);

CREATE INDEX ix_channels_platform_file_name ON channels (platform_id, target_file_name, target_file_size);

CREATE TABLE collections (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    name VARCHAR(400) NOT NULL,
    description TEXT,
    is_public BOOLEAN NOT NULL,
    is_favorite BOOLEAN NOT NULL,
    path_cover_l TEXT,
    path_cover_s TEXT,
    url_cover TEXT,
    user_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_collections_updated_at ON collections (updated_at);

CREATE TABLE deleted_assets (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    rom_id INTEGER NOT NULL,
    slot VARCHAR(255) NOT NULL,
    content_hashes JSON NOT NULL,
    removed_at JSON,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX ix_deleted_assets_user_rom_slot ON deleted_assets (user_id, rom_id, slot);

CREATE INDEX ix_deleted_assets_rom_id ON deleted_assets (rom_id);

CREATE TABLE devices (
    id VARCHAR(255) NOT NULL,
    user_id INTEGER NOT NULL,
    name VARCHAR(255),
    platform VARCHAR(50),
    client VARCHAR(50),
    client_version VARCHAR(50),
    ip_address VARCHAR(45),
    mac_address VARCHAR(17),
    hostname VARCHAR(255),
    client_device_identifier VARCHAR(255),
    sync_mode VARCHAR(13) DEFAULT 'API' NOT NULL,
    sync_enabled BOOLEAN DEFAULT 1 NOT NULL,
    sync_config JSON,
    capabilities JSON,
    last_seen TIMESTAMP,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX ix_devices_user_client_identifier ON devices (user_id, client_device_identifier);

CREATE INDEX ix_devices_last_seen ON devices (last_seen);

CREATE TABLE hidden_entities (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    entity VARCHAR(20) NOT NULL,
    entity_id INTEGER NOT NULL,
    user_id INTEGER,
    group_id INTEGER,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    CONSTRAINT ck_hidden_one_principal CHECK ((user_id IS NULL) <> (group_id IS NULL)),
    FOREIGN KEY(group_id) REFERENCES permission_groups (id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT uq_hidden_entity UNIQUE (entity, entity_id, user_id, group_id)
);

CREATE INDEX ix_hidden_entities_user_id ON hidden_entities (user_id);

CREATE INDEX idx_hidden_group_lookup ON hidden_entities (group_id, entity);

CREATE INDEX ix_hidden_entities_entity_id ON hidden_entities (entity_id);

CREATE INDEX idx_hidden_user_lookup ON hidden_entities (user_id, entity);

CREATE INDEX ix_hidden_entities_group_id ON hidden_entities (group_id);

CREATE TABLE memory_cards (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    emulator VARCHAR(50) NOT NULL,
    platform_id INTEGER,
    name VARCHAR(255) NOT NULL,
    slot INTEGER DEFAULT 1 NOT NULL,
    is_public BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(platform_id) REFERENCES platforms (id) ON DELETE SET NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_memory_cards_public ON memory_cards (is_public);

CREATE INDEX ix_memory_cards_user_emulator ON memory_cards (user_id, emulator);

CREATE TABLE music_playlists (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    name VARCHAR(400) NOT NULL,
    description TEXT,
    is_public BOOLEAN DEFAULT 0 NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT unique_music_playlist_user_name UNIQUE (user_id, name)
);

CREATE TABLE notification_channels (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    type VARCHAR(16) NOT NULL,
    name VARCHAR(100) NOT NULL,
    config TEXT NOT NULL,
    min_level VARCHAR(16) NOT NULL,
    topics JSON,
    enabled BOOLEAN NOT NULL,
    confirmed_at TIMESTAMP,
    last_delivered_at TIMESTAMP,
    last_error VARCHAR(1000),
    consecutive_failures INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_notification_channels_user_id ON notification_channels (user_id);

CREATE TABLE notifications (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    actor_id INTEGER,
    kind VARCHAR(64) NOT NULL,
    level VARCHAR(16) NOT NULL,
    title VARCHAR(255),
    body VARCHAR(1000),
    link VARCHAR(1000),
    icon VARCHAR(64),
    data JSON NOT NULL,
    read_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(actor_id) REFERENCES users (id) ON DELETE SET NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_notifications_user_created ON notifications (user_id, created_at);

CREATE INDEX ix_notifications_actor_id ON notifications (actor_id);

CREATE TABLE rom_files (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    rom_id INTEGER NOT NULL,
    file_name VARCHAR(450) NOT NULL,
    file_path VARCHAR(1000) NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    last_modified DOUBLE,
    crc_hash VARCHAR(100),
    md5_hash VARCHAR(100),
    sha1_hash VARCHAR(100),
    ra_hash VARCHAR(100),
    chd_sha1_hash VARCHAR(100),
    title_id VARCHAR(100),
    title_version INTEGER,
    converto_read_at TIMESTAMP,
    raw_serial VARCHAR(100),
    sigil_features INTEGER,
    n64_header VARCHAR(100),
    n64_md5 VARCHAR(100),
    n64_md5_n64 VARCHAR(100),
    playlist_title_ids JSON,
    archive_members JSON,
    category VARCHAR(11),
    missing_from_fs BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE
);

CREATE INDEX idx_rom_files_md5_hash ON rom_files (md5_hash);

CREATE INDEX idx_rom_files_rom_id_category ON rom_files (rom_id, category);

CREATE INDEX idx_rom_files_crc_hash ON rom_files (crc_hash);

CREATE INDEX idx_rom_files_sha1_hash ON rom_files (sha1_hash);

CREATE INDEX idx_rom_files_chd_sha1_hash ON rom_files (chd_sha1_hash);

CREATE INDEX idx_rom_files_ra_hash ON rom_files (ra_hash);

CREATE TABLE rom_identity_keys (
    provider SMALLINT NOT NULL,
    platform_id INTEGER NOT NULL,
    provider_id VARCHAR(100) NOT NULL,
    rom_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (provider, platform_id, provider_id, rom_id),
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE
);

CREATE INDEX idx_rom_identity_keys_rom_id ON rom_identity_keys (rom_id);

CREATE TABLE rom_notes (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    title VARCHAR(400) NOT NULL,
    content TEXT NOT NULL,
    is_public BOOLEAN NOT NULL,
    tags JSON,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    rom_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    CONSTRAINT unique_rom_user_note_title UNIQUE (rom_id, user_id, title),
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE
);

CREATE INDEX idx_rom_notes_public ON rom_notes (is_public);

CREATE INDEX idx_rom_notes_title ON rom_notes (title);

CREATE TABLE rom_sibling_groups (
    rom_id INTEGER NOT NULL,
    group_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (rom_id),
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE
);

CREATE INDEX idx_rom_sibling_groups_group_id ON rom_sibling_groups (group_id, rom_id);

CREATE TABLE rom_similarity (
    rom_id INTEGER NOT NULL,
    related_rom_id INTEGER NOT NULL,
    score FLOAT NOT NULL,
    reasons JSON,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (rom_id, related_rom_id),
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE,
    FOREIGN KEY(related_rom_id) REFERENCES roms (id) ON DELETE CASCADE
);

CREATE INDEX idx_rom_similarity_rom_score ON rom_similarity (rom_id, score);

CREATE INDEX idx_rom_similarity_related_rom_id ON rom_similarity (related_rom_id);

CREATE TABLE rom_user (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    is_main_sibling BOOLEAN NOT NULL,
    last_played TIMESTAMP,
    backlogged BOOLEAN NOT NULL,
    now_playing BOOLEAN NOT NULL,
    hidden BOOLEAN NOT NULL,
    rating INTEGER NOT NULL,
    difficulty INTEGER NOT NULL,
    completion INTEGER NOT NULL,
    status VARCHAR(13),
    pinned_media JSON,
    rom_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE,
    CONSTRAINT unique_rom_user_props UNIQUE (rom_id, user_id)
);

CREATE INDEX ix_rom_user_user_rom ON rom_user (user_id, rom_id);

CREATE INDEX ix_rom_user_user_last_played ON rom_user (user_id, last_played);

CREATE TABLE roms_facets (
    rom_id INTEGER NOT NULL,
    platform_id INTEGER NOT NULL,
    genres JSON,
    franchises JSON,
    collections JSON,
    companies JSON,
    publishers JSON,
    developers JSON,
    game_modes JSON,
    age_ratings JSON,
    keywords JSON,
    themes JSON,
    player_perspectives JSON,
    player_count VARCHAR(100),
    regions JSON,
    languages JSON,
    tags JSON,
    release_types JSON,
    igdb_id INTEGER,
    ss_id INTEGER,
    moby_id INTEGER,
    launchbox_id INTEGER,
    ra_id INTEGER,
    hasheous_id INTEGER,
    tgdb_id INTEGER,
    flashpoint_id VARCHAR(100),
    hltb_id INTEGER,
    demozoo_id INTEGER,
    pouet_id INTEGER,
    csdb_id INTEGER,
    steam_id INTEGER,
    gog_id INTEGER,
    arcadedb_id VARCHAR(32),
    gamelist_id VARCHAR(100),
    libretro_id VARCHAR(64),
    min_age INTEGER,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (rom_id),
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE
);

CREATE INDEX idx_roms_facets_platform_id ON roms_facets (platform_id);

CREATE TABLE roms_search (
    rom_id INTEGER NOT NULL,
    titles TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (rom_id),
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE
);

CREATE TABLE smart_collections (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    name VARCHAR(400) NOT NULL,
    description TEXT,
    is_public BOOLEAN NOT NULL,
    rom_ids JSON NOT NULL,
    path_covers_small JSON NOT NULL,
    path_covers_large JSON NOT NULL,
    filter_criteria JSON NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_smart_collections_updated_at ON smart_collections (updated_at);

CREATE TABLE steam_library_entries (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    rom_id INTEGER NOT NULL,
    steam_app_id INTEGER NOT NULL,
    playtime_minutes INTEGER NOT NULL,
    last_played_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    CONSTRAINT unique_steam_library_entry UNIQUE (user_id, steam_app_id),
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_steam_library_entries_rom_id ON steam_library_entries (rom_id);

CREATE TABLE streaming_container_adoptions (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    container_key VARCHAR(512) NOT NULL,
    outcome VARCHAR(16) NOT NULL,
    decided_by_user_id INTEGER,
    decided_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    UNIQUE (container_key),
    FOREIGN KEY(decided_by_user_id) REFERENCES users (id) ON DELETE SET NULL
);

CREATE TABLE user_permission_overrides (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    entity VARCHAR(20) NOT NULL,
    action VARCHAR(10) NOT NULL,
    granted BOOLEAN NOT NULL,
    own_only BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    CONSTRAINT uq_user_override UNIQUE (user_id, entity, action),
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_user_permission_overrides_user_id ON user_permission_overrides (user_id);

CREATE TABLE virtual_collection_roms (
    type VARCHAR(50) NOT NULL,
    name VARCHAR(400) NOT NULL,
    rom_id INTEGER NOT NULL,
    path_cover_s TEXT,
    path_cover_l TEXT,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL,
    PRIMARY KEY (type, name, rom_id),
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE
);

CREATE INDEX idx_virtual_collection_roms_rom_id ON virtual_collection_roms (rom_id);

CREATE TABLE client_tokens (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    name VARCHAR(255) NOT NULL,
    hashed_token VARCHAR(64) NOT NULL,
    scopes VARCHAR(1000) NOT NULL,
    expires_at TIMESTAMP,
    last_used_at TIMESTAMP,
    device_id VARCHAR(255),
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY(device_id) REFERENCES devices (id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX ix_client_tokens_hashed_token ON client_tokens (hashed_token);

CREATE INDEX ix_client_tokens_user_id ON client_tokens (user_id);

CREATE INDEX ix_client_tokens_device_id ON client_tokens (device_id);

CREATE TABLE collections_roms (
    collection_id INTEGER NOT NULL,
    rom_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (collection_id, rom_id),
    CONSTRAINT unique_collection_rom UNIQUE (collection_id, rom_id),
    FOREIGN KEY(collection_id) REFERENCES collections (id) ON DELETE CASCADE,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE
);

CREATE TABLE memory_card_versions (
    memory_card_id INTEGER NOT NULL,
    content_hash VARCHAR(32),
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    file_name VARCHAR(450) NOT NULL,
    file_name_no_tags VARCHAR(450) NOT NULL,
    file_name_no_ext VARCHAR(450) NOT NULL,
    file_extension VARCHAR(100) NOT NULL,
    file_path VARCHAR(1000) NOT NULL,
    file_size_bytes INTEGER DEFAULT 0 NOT NULL,
    missing_from_fs BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(memory_card_id) REFERENCES memory_cards (id) ON DELETE CASCADE
);

CREATE INDEX ix_memory_card_versions_card_hash ON memory_card_versions (memory_card_id, content_hash);

CREATE TABLE music_favorite_tracks (
    user_id INTEGER NOT NULL,
    rom_file_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (user_id, rom_file_id),
    FOREIGN KEY(rom_file_id) REFERENCES rom_files (id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE music_playlist_tracks (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    playlist_id INTEGER NOT NULL,
    rom_file_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    CONSTRAINT unique_music_playlist_track UNIQUE (playlist_id, rom_file_id),
    FOREIGN KEY(rom_file_id) REFERENCES rom_files (id) ON DELETE CASCADE,
    FOREIGN KEY(playlist_id) REFERENCES music_playlists (id) ON DELETE CASCADE
);

CREATE INDEX idx_music_playlist_tracks_playlist_position ON music_playlist_tracks (playlist_id, position);

CREATE TABLE play_sessions (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    device_id VARCHAR(255),
    rom_id INTEGER,
    save_slot VARCHAR(255),
    start_time TIMESTAMP NOT NULL,
    end_time TIMESTAMP NOT NULL,
    duration_ms INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE SET NULL,
    FOREIGN KEY(device_id) REFERENCES devices (id) ON DELETE SET NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_play_sessions_user_time ON play_sessions (user_id, start_time);

CREATE UNIQUE INDEX uq_play_session_identity ON play_sessions (user_id, device_id, rom_id, start_time);

CREATE INDEX ix_play_sessions_user_rom ON play_sessions (user_id, rom_id);

CREATE TABLE rom_file_doc_meta (
    rom_file_id INTEGER NOT NULL,
    source VARCHAR(8) NOT NULL,
    source_url TEXT,
    author VARCHAR(512),
    title VARCHAR(512),
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (rom_file_id),
    FOREIGN KEY(rom_file_id) REFERENCES rom_files (id) ON DELETE CASCADE
);

CREATE TABLE rom_file_user (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    rom_file_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    progress FLOAT DEFAULT 0 NOT NULL,
    last_page INTEGER,
    finished BOOLEAN DEFAULT 0 NOT NULL,
    last_read_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY(rom_file_id) REFERENCES rom_files (id) ON DELETE CASCADE,
    CONSTRAINT unique_rom_file_user UNIQUE (rom_file_id, user_id)
);

CREATE INDEX idx_rom_file_user ON rom_file_user (rom_file_id, user_id);

CREATE TABLE saves (
    emulator VARCHAR(50),
    slot VARCHAR(255),
    identity_hash VARCHAR(32),
    appdata_hash VARCHAR(32),
    shape VARCHAR(6),
    format VARCHAR(7),
    emulator_version VARCHAR(100),
    core VARCHAR(50),
    core_version VARCHAR(100),
    origin_device_id VARCHAR(255),
    is_public BOOLEAN DEFAULT 0 NOT NULL,
    is_favorite BOOLEAN DEFAULT 0 NOT NULL,
    labels JSON,
    rom_id INTEGER,
    channel_id CHAR(32),
    content_hash VARCHAR(32),
    user_id INTEGER NOT NULL,
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    file_name VARCHAR(450) NOT NULL,
    file_name_no_tags VARCHAR(450) NOT NULL,
    file_name_no_ext VARCHAR(450) NOT NULL,
    file_extension VARCHAR(100) NOT NULL,
    file_path VARCHAR(1000) NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    missing_from_fs BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE SET NULL,
    FOREIGN KEY(channel_id) REFERENCES channels (id) ON DELETE SET NULL,
    FOREIGN KEY(origin_device_id) REFERENCES devices (id) ON DELETE SET NULL
);

CREATE INDEX ix_saves_channel_updated ON saves (channel_id, updated_at);

CREATE INDEX idx_saves_public ON saves (is_public);

CREATE INDEX ix_saves_rom_user_slot_updated ON saves (rom_id, user_id, slot, updated_at);

CREATE INDEX ix_saves_slot ON saves (slot);

CREATE INDEX ix_saves_origin_device_id ON saves (origin_device_id);

CREATE INDEX ix_saves_rom_user_hash ON saves (rom_id, user_id, content_hash);

CREATE TABLE sync_sessions (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    device_id VARCHAR(255) NOT NULL,
    user_id INTEGER NOT NULL,
    status VARCHAR(11) DEFAULT 'PENDING' NOT NULL,
    initiated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    completed_at TIMESTAMP,
    operations_planned INTEGER DEFAULT 0 NOT NULL,
    operations_completed INTEGER DEFAULT 0 NOT NULL,
    operations_failed INTEGER DEFAULT 0 NOT NULL,
    error_message VARCHAR(1000),
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(device_id) REFERENCES devices (id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_sync_sessions_user_id ON sync_sessions (user_id);

CREATE INDEX ix_sync_sessions_status ON sync_sessions (status);

CREATE INDEX ix_sync_sessions_device_id ON sync_sessions (device_id);

CREATE TABLE track_meta (
    rom_file_id INTEGER NOT NULL,
    rom_id INTEGER NOT NULL,
    title VARCHAR(512),
    artist VARCHAR(512),
    album VARCHAR(512),
    genre VARCHAR(255),
    year SMALLINT,
    track SMALLINT,
    disc SMALLINT,
    duration_seconds FLOAT,
    has_embedded_cover BOOLEAN DEFAULT 0 NOT NULL,
    cover_path VARCHAR(1024),
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (rom_file_id),
    FOREIGN KEY(rom_file_id) REFERENCES rom_files (id) ON DELETE CASCADE,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE
);

CREATE INDEX idx_track_meta_album ON track_meta (album);

CREATE INDEX idx_track_meta_year ON track_meta (year);

CREATE INDEX idx_track_meta_duration ON track_meta (duration_seconds);

CREATE INDEX idx_track_meta_artist ON track_meta (artist);

CREATE INDEX idx_track_meta_rom_id ON track_meta (rom_id);

CREATE TABLE device_save_sync (
    device_id VARCHAR(255) NOT NULL,
    save_id INTEGER NOT NULL,
    last_synced_at TIMESTAMP NOT NULL,
    is_untracked BOOLEAN DEFAULT 0 NOT NULL,
    last_sync_hash VARCHAR(32),
    last_sync_server_hash VARCHAR(32),
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (device_id, save_id),
    FOREIGN KEY(save_id) REFERENCES saves (id) ON DELETE CASCADE,
    FOREIGN KEY(device_id) REFERENCES devices (id) ON DELETE CASCADE
);

CREATE INDEX ix_device_save_sync_save_id ON device_save_sync (save_id);

CREATE TABLE snapshots (
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    author_user_id INTEGER,
    rom_id INTEGER,
    channel_id CHAR(32),
    parent_snapshot_id INTEGER,
    kind VARCHAR(8) NOT NULL,
    is_public BOOLEAN DEFAULT 0 NOT NULL,
    save_id INTEGER,
    digest VARCHAR(64) NOT NULL,
    rom_sha1 VARCHAR(100),
    is_hardcore BOOLEAN DEFAULT 0 NOT NULL,
    save_target VARCHAR(100),
    emulator VARCHAR(50),
    origin_device_id VARCHAR(255),
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(save_id) REFERENCES saves (id) ON DELETE RESTRICT,
    FOREIGN KEY(channel_id) REFERENCES channels (id) ON DELETE CASCADE,
    FOREIGN KEY(author_user_id) REFERENCES users (id) ON DELETE SET NULL,
    FOREIGN KEY(origin_device_id) REFERENCES devices (id) ON DELETE SET NULL,
    FOREIGN KEY(parent_snapshot_id) REFERENCES snapshots (id) ON DELETE SET NULL,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE SET NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_snapshots_parent_snapshot_id ON snapshots (parent_snapshot_id);

CREATE INDEX ix_snapshots_user_id ON snapshots (user_id);

CREATE INDEX ix_snapshots_channel_id ON snapshots (channel_id);

CREATE INDEX ix_snapshots_origin_device_id ON snapshots (origin_device_id);

CREATE INDEX ix_snapshots_author_user_id ON snapshots (author_user_id);

CREATE INDEX ix_snapshots_save_id ON snapshots (save_id);

CREATE INDEX ix_snapshots_rom_id ON snapshots (rom_id);

CREATE TABLE states (
    emulator VARCHAR(50),
    is_public BOOLEAN DEFAULT 0 NOT NULL,
    is_favorite BOOLEAN DEFAULT 0 NOT NULL,
    labels JSON,
    disc_file_id INTEGER,
    core VARCHAR(50),
    emulator_version VARCHAR(100),
    core_version VARCHAR(100),
    origin_device_id VARCHAR(255),
    save_id INTEGER,
    rom_id INTEGER,
    channel_id CHAR(32),
    content_hash VARCHAR(32),
    user_id INTEGER NOT NULL,
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    file_name VARCHAR(450) NOT NULL,
    file_name_no_tags VARCHAR(450) NOT NULL,
    file_name_no_ext VARCHAR(450) NOT NULL,
    file_extension VARCHAR(100) NOT NULL,
    file_path VARCHAR(1000) NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    missing_from_fs BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(save_id) REFERENCES saves (id) ON DELETE SET NULL,
    FOREIGN KEY(disc_file_id) REFERENCES rom_files (id) ON DELETE SET NULL,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE SET NULL,
    FOREIGN KEY(origin_device_id) REFERENCES devices (id) ON DELETE SET NULL,
    FOREIGN KEY(channel_id) REFERENCES channels (id) ON DELETE SET NULL
);

CREATE INDEX ix_states_channel_id ON states (channel_id);

CREATE INDEX ix_states_disc_file_id ON states (disc_file_id);

CREATE INDEX ix_states_origin_device_id ON states (origin_device_id);

CREATE INDEX idx_states_public ON states (is_public);

CREATE INDEX ix_states_save_id ON states (save_id);

CREATE INDEX ix_states_rom_user ON states (rom_id, user_id);

CREATE TABLE device_channel_sync (
    device_id VARCHAR(255) NOT NULL,
    channel_id CHAR(32) NOT NULL,
    base_snapshot_id INTEGER,
    synced_at TIMESTAMP NOT NULL,
    latest_known_id INTEGER,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (device_id, channel_id),
    FOREIGN KEY(latest_known_id) REFERENCES snapshots (id) ON DELETE SET NULL,
    FOREIGN KEY(channel_id) REFERENCES channels (id) ON DELETE CASCADE,
    FOREIGN KEY(base_snapshot_id) REFERENCES snapshots (id) ON DELETE SET NULL,
    FOREIGN KEY(device_id) REFERENCES devices (id) ON DELETE CASCADE
);

CREATE INDEX ix_device_channel_sync_latest_known_id ON device_channel_sync (latest_known_id);

CREATE INDEX ix_device_channel_sync_channel_id ON device_channel_sync (channel_id);

CREATE INDEX ix_device_channel_sync_base_snapshot_id ON device_channel_sync (base_snapshot_id);

CREATE TABLE screenshots (
    is_gallery BOOLEAN DEFAULT 0 NOT NULL,
    is_public BOOLEAN DEFAULT 0 NOT NULL,
    save_id INTEGER,
    state_id INTEGER,
    rom_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    file_name VARCHAR(450) NOT NULL,
    file_name_no_tags VARCHAR(450) NOT NULL,
    file_name_no_ext VARCHAR(450) NOT NULL,
    file_extension VARCHAR(100) NOT NULL,
    file_path VARCHAR(1000) NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    missing_from_fs BOOLEAN DEFAULT 0 NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    FOREIGN KEY(rom_id) REFERENCES roms (id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY(state_id) REFERENCES states (id) ON DELETE CASCADE,
    FOREIGN KEY(save_id) REFERENCES saves (id) ON DELETE CASCADE
);

CREATE INDEX idx_screenshots_public ON screenshots (is_public);

CREATE UNIQUE INDEX ix_screenshots_save_id ON screenshots (save_id);

CREATE INDEX ix_screenshots_rom_user ON screenshots (rom_id, user_id);

CREATE UNIQUE INDEX ix_screenshots_state_id ON screenshots (state_id);

CREATE TABLE snapshot_pins (
    snapshot_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (snapshot_id, user_id),
    FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    FOREIGN KEY(snapshot_id) REFERENCES snapshots (id) ON DELETE CASCADE
);

CREATE INDEX ix_snapshot_pins_user_id ON snapshot_pins (user_id);

CREATE TABLE snapshot_states (
    snapshot_id INTEGER NOT NULL,
    core VARCHAR(50) NOT NULL,
    slot VARCHAR(50) NOT NULL,
    state_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    updated_at TIMESTAMP DEFAULT (strftime('%Y-%m-%d %H:%M:%f000', 'now')) NOT NULL,
    PRIMARY KEY (snapshot_id, core, slot),
    FOREIGN KEY(state_id) REFERENCES states (id) ON DELETE RESTRICT,
    FOREIGN KEY(snapshot_id) REFERENCES snapshots (id) ON DELETE CASCADE
);

CREATE INDEX ix_snapshot_states_state_id ON snapshot_states (state_id);

CREATE INDEX idx_roms_search_cover ON roms (id, name_sort_key, platform_id, min_age);

CREATE INDEX ix_collections_user_id ON collections (user_id);

CREATE INDEX ix_smart_collections_user_id ON smart_collections (user_id);

CREATE INDEX ix_rom_notes_user_id ON rom_notes (user_id);

CREATE INDEX ix_firmware_platform_id ON firmware (platform_id);

CREATE INDEX ix_collections_roms_rom_id ON collections_roms (rom_id);

CREATE INDEX ix_music_playlist_tracks_rom_file_id ON music_playlist_tracks (rom_file_id);

CREATE INDEX ix_music_favorite_tracks_rom_file_id ON music_favorite_tracks (rom_file_id);

CREATE INDEX ix_play_sessions_rom_id ON play_sessions (rom_id);

CREATE INDEX ix_play_sessions_device_id ON play_sessions (device_id);

CREATE INDEX ix_saves_user_id ON saves (user_id);

CREATE INDEX ix_states_user_id ON states (user_id);

CREATE INDEX ix_screenshots_user_id ON screenshots (user_id);

CREATE INDEX ix_rom_file_user_user_id ON rom_file_user (user_id);

CREATE INDEX ix_memory_cards_platform_id ON memory_cards (platform_id);

CREATE INDEX ix_streaming_container_adoptions_decided_by_user_id ON streaming_container_adoptions (decided_by_user_id);

CREATE INDEX idx_roms_fs_name_no_ext_lower ON roms (lower(fs_name_no_ext));

CREATE TRIGGER virtual_collection_roms_ai AFTER INSERT ON roms FOR EACH ROW BEGIN INSERT OR IGNORE INTO virtual_collection_roms (rom_id, type, name, path_cover_s, path_cover_l, created_at, updated_at) SELECT DISTINCT NEW.id, 'genre', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_genres) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'franchise', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_franchises) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'collection', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_collections) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'mode', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_game_modes) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'company', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_companies) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'publisher', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_publishers) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'developer', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_developers) j WHERE j.value IS NOT NULL AND j.value != ''; END;

CREATE TRIGGER rom_identity_keys_ai AFTER INSERT ON roms FOR EACH ROW BEGIN INSERT OR IGNORE INTO rom_identity_keys (provider, platform_id, provider_id, rom_id) SELECT 0, NEW.platform_id, CAST(NEW.igdb_id AS TEXT), NEW.id WHERE NEW.igdb_id IS NOT NULL UNION ALL SELECT 1, NEW.platform_id, CAST(NEW.moby_id AS TEXT), NEW.id WHERE NEW.moby_id IS NOT NULL UNION ALL SELECT 2, NEW.platform_id, CAST(NEW.ss_id AS TEXT), NEW.id WHERE NEW.ss_id IS NOT NULL UNION ALL SELECT 3, NEW.platform_id, CAST(NEW.launchbox_id AS TEXT), NEW.id WHERE NEW.launchbox_id IS NOT NULL UNION ALL SELECT 4, NEW.platform_id, CAST(NEW.ra_id AS TEXT), NEW.id WHERE NEW.ra_id IS NOT NULL UNION ALL SELECT 5, NEW.platform_id, CAST(NEW.hasheous_id AS TEXT), NEW.id WHERE NEW.hasheous_id IS NOT NULL UNION ALL SELECT 6, NEW.platform_id, CAST(NEW.tgdb_id AS TEXT), NEW.id WHERE NEW.tgdb_id IS NOT NULL UNION ALL SELECT 7, NEW.platform_id, CAST(NEW.steam_id AS TEXT), NEW.id WHERE NEW.steam_id IS NOT NULL UNION ALL SELECT 8, NEW.platform_id, CAST(NEW.flashpoint_id AS TEXT), NEW.id WHERE NEW.flashpoint_id IS NOT NULL UNION ALL SELECT 9, NEW.platform_id, CAST(NEW.gog_id AS TEXT), NEW.id WHERE NEW.gog_id IS NOT NULL; END;

CREATE TRIGGER roms_search_after_insert AFTER INSERT ON roms FOR EACH ROW BEGIN INSERT INTO roms_search (rom_id, titles) VALUES (NEW.id, COALESCE(NEW.search_titles, char(31, 31))) ON CONFLICT (rom_id) DO UPDATE SET titles = excluded.titles, updated_at = strftime('%Y-%m-%d %H:%M:%f000', 'now'); END;

CREATE TRIGGER virtual_collection_roms_au AFTER UPDATE ON roms FOR EACH ROW WHEN NEW.generated_genres IS NOT OLD.generated_genres OR NEW.generated_franchises IS NOT OLD.generated_franchises OR NEW.generated_collections IS NOT OLD.generated_collections OR NEW.generated_game_modes IS NOT OLD.generated_game_modes OR NEW.generated_companies IS NOT OLD.generated_companies OR NEW.generated_publishers IS NOT OLD.generated_publishers OR NEW.generated_developers IS NOT OLD.generated_developers OR NEW.path_cover_s IS NOT OLD.path_cover_s OR NEW.path_cover_l IS NOT OLD.path_cover_l BEGIN DELETE FROM virtual_collection_roms WHERE rom_id = NEW.id; INSERT OR IGNORE INTO virtual_collection_roms (rom_id, type, name, path_cover_s, path_cover_l, created_at, updated_at) SELECT DISTINCT NEW.id, 'genre', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_genres) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'franchise', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_franchises) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'collection', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_collections) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'mode', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_game_modes) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'company', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_companies) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'publisher', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_publishers) j WHERE j.value IS NOT NULL AND j.value != '' UNION ALL SELECT DISTINCT NEW.id, 'developer', substr(j.value, 1, 400), NEW.path_cover_s, NEW.path_cover_l, strftime('%Y-%m-%d %H:%M:%f000', 'now'), strftime('%Y-%m-%d %H:%M:%f000', 'now') FROM json_each(NEW.generated_developers) j WHERE j.value IS NOT NULL AND j.value != ''; END;

CREATE TRIGGER rom_identity_keys_au AFTER UPDATE ON roms FOR EACH ROW WHEN NEW.platform_id IS NOT OLD.platform_id OR NEW.igdb_id IS NOT OLD.igdb_id OR NEW.moby_id IS NOT OLD.moby_id OR NEW.ss_id IS NOT OLD.ss_id OR NEW.launchbox_id IS NOT OLD.launchbox_id OR NEW.ra_id IS NOT OLD.ra_id OR NEW.hasheous_id IS NOT OLD.hasheous_id OR NEW.tgdb_id IS NOT OLD.tgdb_id OR NEW.steam_id IS NOT OLD.steam_id OR NEW.flashpoint_id IS NOT OLD.flashpoint_id OR NEW.gog_id IS NOT OLD.gog_id BEGIN DELETE FROM rom_identity_keys WHERE rom_id = NEW.id; INSERT OR IGNORE INTO rom_identity_keys (provider, platform_id, provider_id, rom_id) SELECT 0, NEW.platform_id, CAST(NEW.igdb_id AS TEXT), NEW.id WHERE NEW.igdb_id IS NOT NULL UNION ALL SELECT 1, NEW.platform_id, CAST(NEW.moby_id AS TEXT), NEW.id WHERE NEW.moby_id IS NOT NULL UNION ALL SELECT 2, NEW.platform_id, CAST(NEW.ss_id AS TEXT), NEW.id WHERE NEW.ss_id IS NOT NULL UNION ALL SELECT 3, NEW.platform_id, CAST(NEW.launchbox_id AS TEXT), NEW.id WHERE NEW.launchbox_id IS NOT NULL UNION ALL SELECT 4, NEW.platform_id, CAST(NEW.ra_id AS TEXT), NEW.id WHERE NEW.ra_id IS NOT NULL UNION ALL SELECT 5, NEW.platform_id, CAST(NEW.hasheous_id AS TEXT), NEW.id WHERE NEW.hasheous_id IS NOT NULL UNION ALL SELECT 6, NEW.platform_id, CAST(NEW.tgdb_id AS TEXT), NEW.id WHERE NEW.tgdb_id IS NOT NULL UNION ALL SELECT 7, NEW.platform_id, CAST(NEW.steam_id AS TEXT), NEW.id WHERE NEW.steam_id IS NOT NULL UNION ALL SELECT 8, NEW.platform_id, CAST(NEW.flashpoint_id AS TEXT), NEW.id WHERE NEW.flashpoint_id IS NOT NULL UNION ALL SELECT 9, NEW.platform_id, CAST(NEW.gog_id AS TEXT), NEW.id WHERE NEW.gog_id IS NOT NULL; END;

CREATE TRIGGER roms_search_after_update AFTER UPDATE ON roms FOR EACH ROW WHEN NEW.search_titles IS NOT OLD.search_titles BEGIN INSERT INTO roms_search (rom_id, titles) VALUES (NEW.id, COALESCE(NEW.search_titles, char(31, 31))) ON CONFLICT (rom_id) DO UPDATE SET titles = excluded.titles, updated_at = strftime('%Y-%m-%d %H:%M:%f000', 'now'); END;

CREATE TRIGGER roms_facets_after_insert AFTER INSERT ON roms FOR EACH ROW BEGIN INSERT INTO roms_facets (rom_id, platform_id, genres, franchises, collections, companies, game_modes, age_ratings, player_count, regions, languages, tags, publishers, developers, igdb_id, ss_id, moby_id, launchbox_id, ra_id, hasheous_id, tgdb_id, flashpoint_id, hltb_id, demozoo_id, pouet_id, csdb_id, gamelist_id, libretro_id, steam_id, keywords, themes, player_perspectives, min_age, release_types, gog_id, arcadedb_id) VALUES (NEW.id, NEW.platform_id, NEW.generated_genres, NEW.generated_franchises, NEW.generated_collections, NEW.generated_companies, NEW.generated_game_modes, COALESCE(json_extract(NEW.manual_metadata, '$.age_ratings'), CASE WHEN json_array_length(NEW.igdb_metadata, '$.age_ratings') > 0 THEN (SELECT json_group_array(json_extract(e.value, '$.rating')) FROM json_each(NEW.igdb_metadata, '$.age_ratings') e) END, CASE WHEN json_array_length(NEW.ss_metadata, '$.age_ratings') > 0 THEN (SELECT json_group_array(json_extract(e.value, '$.rating')) FROM json_each(NEW.ss_metadata, '$.age_ratings') e) END, CASE WHEN json_extract(NEW.launchbox_metadata, '$.esrb') IS NOT NULL AND json_extract(NEW.launchbox_metadata, '$.esrb') != '' THEN json_array(json_extract(NEW.launchbox_metadata, '$.esrb')) END, CASE WHEN json_array_length(NEW.gog_metadata, '$.age_ratings') > 0 THEN (SELECT json_group_array(json_extract(e.value, '$.rating')) FROM json_each(NEW.gog_metadata, '$.age_ratings') e) END, json_array()), NEW.generated_player_count, NEW.regions, NEW.languages, NEW.tags, NEW.generated_publishers, NEW.generated_developers, NEW.igdb_id, NEW.ss_id, NEW.moby_id, NEW.launchbox_id, NEW.ra_id, NEW.hasheous_id, NEW.tgdb_id, NEW.flashpoint_id, NEW.hltb_id, NEW.demozoo_id, NEW.pouet_id, NEW.csdb_id, NEW.gamelist_id, NEW.libretro_id, NEW.steam_id, NEW.generated_keywords, NEW.generated_themes, NEW.generated_player_perspectives, NEW.min_age, NEW.release_types, NEW.gog_id, NEW.arcadedb_id) ON CONFLICT (rom_id) DO UPDATE SET platform_id = excluded.platform_id, genres = excluded.genres, franchises = excluded.franchises, collections = excluded.collections, companies = excluded.companies, game_modes = excluded.game_modes, age_ratings = excluded.age_ratings, player_count = excluded.player_count, regions = excluded.regions, languages = excluded.languages, tags = excluded.tags, publishers = excluded.publishers, developers = excluded.developers, igdb_id = excluded.igdb_id, ss_id = excluded.ss_id, moby_id = excluded.moby_id, launchbox_id = excluded.launchbox_id, ra_id = excluded.ra_id, hasheous_id = excluded.hasheous_id, tgdb_id = excluded.tgdb_id, flashpoint_id = excluded.flashpoint_id, hltb_id = excluded.hltb_id, demozoo_id = excluded.demozoo_id, pouet_id = excluded.pouet_id, csdb_id = excluded.csdb_id, gamelist_id = excluded.gamelist_id, libretro_id = excluded.libretro_id, steam_id = excluded.steam_id, keywords = excluded.keywords, themes = excluded.themes, player_perspectives = excluded.player_perspectives, min_age = excluded.min_age, release_types = excluded.release_types, gog_id = excluded.gog_id, arcadedb_id = excluded.arcadedb_id, updated_at = strftime('%Y-%m-%d %H:%M:%f000', 'now'); END;

CREATE TRIGGER roms_facets_after_update AFTER UPDATE ON roms FOR EACH ROW BEGIN INSERT INTO roms_facets (rom_id, platform_id, genres, franchises, collections, companies, game_modes, age_ratings, player_count, regions, languages, tags, publishers, developers, igdb_id, ss_id, moby_id, launchbox_id, ra_id, hasheous_id, tgdb_id, flashpoint_id, hltb_id, demozoo_id, pouet_id, csdb_id, gamelist_id, libretro_id, steam_id, keywords, themes, player_perspectives, min_age, release_types, gog_id, arcadedb_id) VALUES (NEW.id, NEW.platform_id, NEW.generated_genres, NEW.generated_franchises, NEW.generated_collections, NEW.generated_companies, NEW.generated_game_modes, COALESCE(json_extract(NEW.manual_metadata, '$.age_ratings'), CASE WHEN json_array_length(NEW.igdb_metadata, '$.age_ratings') > 0 THEN (SELECT json_group_array(json_extract(e.value, '$.rating')) FROM json_each(NEW.igdb_metadata, '$.age_ratings') e) END, CASE WHEN json_array_length(NEW.ss_metadata, '$.age_ratings') > 0 THEN (SELECT json_group_array(json_extract(e.value, '$.rating')) FROM json_each(NEW.ss_metadata, '$.age_ratings') e) END, CASE WHEN json_extract(NEW.launchbox_metadata, '$.esrb') IS NOT NULL AND json_extract(NEW.launchbox_metadata, '$.esrb') != '' THEN json_array(json_extract(NEW.launchbox_metadata, '$.esrb')) END, CASE WHEN json_array_length(NEW.gog_metadata, '$.age_ratings') > 0 THEN (SELECT json_group_array(json_extract(e.value, '$.rating')) FROM json_each(NEW.gog_metadata, '$.age_ratings') e) END, json_array()), NEW.generated_player_count, NEW.regions, NEW.languages, NEW.tags, NEW.generated_publishers, NEW.generated_developers, NEW.igdb_id, NEW.ss_id, NEW.moby_id, NEW.launchbox_id, NEW.ra_id, NEW.hasheous_id, NEW.tgdb_id, NEW.flashpoint_id, NEW.hltb_id, NEW.demozoo_id, NEW.pouet_id, NEW.csdb_id, NEW.gamelist_id, NEW.libretro_id, NEW.steam_id, NEW.generated_keywords, NEW.generated_themes, NEW.generated_player_perspectives, NEW.min_age, NEW.release_types, NEW.gog_id, NEW.arcadedb_id) ON CONFLICT (rom_id) DO UPDATE SET platform_id = excluded.platform_id, genres = excluded.genres, franchises = excluded.franchises, collections = excluded.collections, companies = excluded.companies, game_modes = excluded.game_modes, age_ratings = excluded.age_ratings, player_count = excluded.player_count, regions = excluded.regions, languages = excluded.languages, tags = excluded.tags, publishers = excluded.publishers, developers = excluded.developers, igdb_id = excluded.igdb_id, ss_id = excluded.ss_id, moby_id = excluded.moby_id, launchbox_id = excluded.launchbox_id, ra_id = excluded.ra_id, hasheous_id = excluded.hasheous_id, tgdb_id = excluded.tgdb_id, flashpoint_id = excluded.flashpoint_id, hltb_id = excluded.hltb_id, demozoo_id = excluded.demozoo_id, pouet_id = excluded.pouet_id, csdb_id = excluded.csdb_id, gamelist_id = excluded.gamelist_id, libretro_id = excluded.libretro_id, steam_id = excluded.steam_id, keywords = excluded.keywords, themes = excluded.themes, player_perspectives = excluded.player_perspectives, min_age = excluded.min_age, release_types = excluded.release_types, gog_id = excluded.gog_id, arcadedb_id = excluded.arcadedb_id, updated_at = strftime('%Y-%m-%d %H:%M:%f000', 'now'); END;

CREATE VIEW roms_metadata AS
SELECT
    id AS rom_id,
    strftime('%Y-%m-%d %H:%M:%f000', 'now') AS created_at,
    strftime('%Y-%m-%d %H:%M:%f000', 'now') AS updated_at,
    generated_genres AS genres,
    generated_franchises AS franchises,
    generated_collections AS collections,
    generated_companies AS companies,
    generated_game_modes AS game_modes,
    COALESCE(json_extract(roms.manual_metadata, '$.age_ratings'), CASE WHEN json_array_length(roms.igdb_metadata, '$.age_ratings') > 0 THEN (SELECT json_group_array(json_extract(e.value, '$.rating')) FROM json_each(roms.igdb_metadata, '$.age_ratings') e) END, CASE WHEN json_array_length(roms.ss_metadata, '$.age_ratings') > 0 THEN (SELECT json_group_array(json_extract(e.value, '$.rating')) FROM json_each(roms.ss_metadata, '$.age_ratings') e) END, CASE WHEN json_extract(roms.launchbox_metadata, '$.esrb') IS NOT NULL AND json_extract(roms.launchbox_metadata, '$.esrb') != '' THEN json_array(json_extract(roms.launchbox_metadata, '$.esrb')) END, CASE WHEN json_array_length(roms.gog_metadata, '$.age_ratings') > 0 THEN (SELECT json_group_array(json_extract(e.value, '$.rating')) FROM json_each(roms.gog_metadata, '$.age_ratings') e) END, json_array()) AS age_ratings,
    generated_first_release_date AS first_release_date,
    generated_average_rating AS average_rating,
    generated_player_count AS player_count,
    generated_publishers AS publishers,
    generated_developers AS developers,
    generated_keywords AS keywords,
    generated_themes AS themes,
    generated_player_perspectives AS player_perspectives,
    generated_rating_count AS rating_count
FROM roms;

CREATE VIEW sibling_roms AS SELECT g1.rom_id, g2.rom_id AS sibling_rom_id, strftime('%Y-%m-%d %H:%M:%f000', 'now') AS created_at, strftime('%Y-%m-%d %H:%M:%f000', 'now') AS updated_at FROM rom_sibling_groups g1 JOIN rom_sibling_groups g2 ON g1.group_id = g2.group_id AND g1.rom_id <> g2.rom_id;

CREATE VIEW virtual_collections AS SELECT name, type, 'Autogenerated ' || name || ' collection' AS description, strftime('%Y-%m-%d %H:%M:%f000', 'now') AS created_at, strftime('%Y-%m-%d %H:%M:%f000', 'now') AS updated_at, json_group_array(rom_id) AS rom_ids FROM virtual_collection_roms GROUP BY type, name HAVING count(DISTINCT rom_id) > 2;

INSERT INTO permission_groups (id, name, description, is_default, system_key, color, hide_unrated_roms) VALUES (1, 'Viewer', 'Read the library; manage only your own collections, assets and devices.', 1, 'viewer', '#3b82f6', 0);

INSERT INTO permission_groups (id, name, description, is_default, system_key, color, hide_unrated_roms) VALUES (2, 'Editor', 'Viewer access plus library-wide create/edit/delete of roms, platforms and firmware.', 0, 'editor', '#f59e0b', 0);

INSERT INTO permission_group_grants (group_id, entity, action, own_only) VALUES
  (1, 'roms', 'read', 0),
  (1, 'platforms', 'read', 0),
  (1, 'firmware', 'read', 0),
  (1, 'collections', 'read', 0),
  (1, 'collections', 'write', 1),
  (1, 'collections', 'delete', 1),
  (1, 'playlists', 'read', 0),
  (1, 'playlists', 'write', 1),
  (1, 'playlists', 'delete', 1),
  (1, 'assets', 'read', 0),
  (1, 'assets', 'write', 1),
  (1, 'assets', 'delete', 1),
  (1, 'devices', 'read', 1),
  (1, 'devices', 'write', 1),
  (1, 'devices', 'delete', 1),
  (1, 'streaming', 'read', 0),
  (1, 'streaming', 'write', 0),
  (1, 'emulation', 'read', 0),
  (1, 'emulation', 'write', 0);

INSERT INTO permission_group_grants (group_id, entity, action, own_only) VALUES
  (2, 'roms', 'read', 0),
  (2, 'platforms', 'read', 0),
  (2, 'firmware', 'read', 0),
  (2, 'collections', 'read', 0),
  (2, 'collections', 'write', 1),
  (2, 'collections', 'delete', 1),
  (2, 'playlists', 'read', 0),
  (2, 'playlists', 'write', 1),
  (2, 'playlists', 'delete', 1),
  (2, 'assets', 'read', 0),
  (2, 'assets', 'write', 1),
  (2, 'assets', 'delete', 1),
  (2, 'devices', 'read', 1),
  (2, 'devices', 'write', 1),
  (2, 'devices', 'delete', 1),
  (2, 'streaming', 'read', 0),
  (2, 'streaming', 'write', 0),
  (2, 'emulation', 'read', 0),
  (2, 'emulation', 'write', 0),
  (2, 'roms', 'write', 0),
  (2, 'roms', 'delete', 0),
  (2, 'platforms', 'write', 0),
  (2, 'platforms', 'delete', 0),
  (2, 'firmware', 'write', 0),
  (2, 'firmware', 'delete', 0);
