local preview = require("ltx.ui.preview")

return {
  close_preview = preview.close_preview,
  begin_loading = preview.begin_loading,
  is_current_seq = preview.is_current_seq,
  cancel_loading = preview.cancel_loading,
  show_preview = preview.show_preview,
}
