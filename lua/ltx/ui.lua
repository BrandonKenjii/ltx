local history = require("ltx.ui.history")
local preview = require("ltx.ui.preview")
local watch = require("ltx.ui.watch")

return {
  record_session = history.record_session,
  list_history = history.list_history,
  close_preview = preview.close_preview,
  begin_loading = preview.begin_loading,
  is_current_seq = preview.is_current_seq,
  cancel_loading = preview.cancel_loading,
  show_preview = preview.show_preview,
  watch_start = watch.watch_start,
  watch_stop = watch.watch_stop,
  watch_toggle = watch.watch_toggle,
  show_latest = watch.show_latest,
  pick = watch.pick,
  is_watching = watch.is_watching,
}
