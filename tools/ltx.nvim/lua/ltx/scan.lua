local cursor = require("ltx.scan.cursor")
local preamble = require("ltx.scan.preamble")
local spans = require("ltx.scan.spans")

return {
  is_diagram = spans.is_diagram,
  find_spans = spans.find_spans,
  at_cursor = cursor.at_cursor,
  get_range_text = cursor.get_range_text,
  extract_tex_preamble = preamble.extract_tex_preamble,
  tex_preamble_for_buf = preamble.tex_preamble_for_buf,
  with_tex_preamble = preamble.with_tex_preamble,
  extract_typst_preamble = preamble.extract_typst_preamble,
  typst_preamble_for_buf = preamble.typst_preamble_for_buf,
}
