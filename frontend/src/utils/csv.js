// One quoted CSV cell. Text that a spreadsheet would run as a formula gets a leading
// apostrophe: names, user agents and attempted usernames in exports are chosen by others.
export function csvCell (value) {
  let text = String(value ?? '')
  if (/^[=+\-@\t\r]/.test(text) && !/^[+-]?\d+(?:\.\d+)?$/.test(text)) text = "'" + text
  return '"' + text.replace(/"/g, '""') + '"'
}

export const csvRow = (values) => values.map(csvCell).join(',')
