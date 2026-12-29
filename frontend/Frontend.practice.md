- every locale gets the key: A new translation key is added to every locale directory in the same change, never only to en_US.
  when: edit frontend/src/locales/en_US/*.json
  step: add the key to the same file in every locale directory
  step: run python3 src/locales/check_i18n_locales.py in frontend
  step: run python3 src/locales/check_i18n_sorted.py in frontend
  pitfall: a permission entity had no label, so the permissions matrix rendered the raw key settings.perm-entity.playlists (37b5b367f)
  learned: 37b5b367f, 5088a3bbc
  because: vue-i18n falls back to the raw key, so a missing locale entry shows users a dotted key instead of text
- every home row has a setting: A new row on Home ships with its own show toggle in Settings > User Interface, so a user can hide it.
  when: edit frontend/src/app/_home/Home.page.vue adding <CardRow
  step: add a show<Row> key to UI_SETTINGS_KEYS in src/app/composables/useUISettings.ts, with the default the product wants
  step: add a SettingsToggleRow for it under the Home sections subsection of src/app/_user-interface/UserInterface.page.vue
  step: gate the row's v-if on the toggle, and skip the row's fetch while the toggle is off
  step: add show-<row> and show-<row>-desc to settings.json in every locale
  step: test in src/app/_home/Home.test.ts that the row and its request are skipped while the toggle is off
  pitfall: the Recent achievements row shipped with no toggle, so users with RetroAchievements linked could not hide it (488db52d4)
  learned: 488db52d4
  because: every other Home row can be turned off from Settings, and a row without a toggle is one users cannot remove
- every home widget has a setting: A new Home widget ships with its own toggle under Widgets in Settings > User Interface, so a user can hide it.
  when: edit frontend/src/app/components/Home/Widgets/widgets.ts adding enabledKey
  step: add the widget<Name> key named by enabledKey to UI_SETTINGS_KEYS in src/app/composables/useUISettings.ts, and its id to the widgetOrder default
  step: add a SettingsToggleRow for it under the Widgets subsection of src/app/_user-interface/UserInterface.page.vue, disabled while showHomeWidgets is off
  step: add settings.widget-<name> and settings.widget-<name>-desc to settings.json in every locale
  step: test the widget's empty state, and that it sends no request when it has nothing to show
  pitfall: the Recent achievements card first shipped as a Home row with no toggle, so users with RetroAchievements linked could not hide it (488db52d4)
  learned: 488db52d4
  because: WidgetDef types the enabledKey, but the Settings toggle rows are written by hand, so a widget can ship with a key no user can reach
