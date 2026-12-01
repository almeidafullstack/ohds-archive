/**
 * Photo triage endpoint for the "Photo Map Archive Upload" form.
 *
 * Lets tools/triage.py read new submissions and their uploaded photos, and mark
 * rows once they are handled, without anyone needing a Drive share or a Google
 * connector. It runs as the account that owns the form, so it sees the upload
 * folder that account sees.
 *
 * It never returns the submitter's name or email. Those stay in the sheet.
 *
 * One-time setup (form owner, about five minutes)
 *   1. Open the responses sheet. Extensions > Apps Script.
 *   2. Replace the sample code with this file. Save.
 *   3. Project Settings (gear) > Script Properties > Add property:
 *        TOKEN = a long random string (e.g. run `openssl rand -hex 24` in Terminal)
 *   4. Deploy > New deployment > type "Web app".
 *        Execute as: Me.  Who has access: Anyone.
 *      Approve the permissions. Copy the Web app URL.
 *   5. Give the URL and the TOKEN to whoever runs the triage, privately.
 *      They go in tools/triage/.env, which git ignores.
 *
 * "Anyone" only means Google does not ask for a login: every call must carry the
 * TOKEN, and photo downloads are limited to files linked from this sheet.
 *
 * After editing this file: Deploy > Manage deployments > edit > Version: New.
 */

const STATUS_HEADER = 'Triage status';
const NOTE_HEADER   = 'Triage note';
const STATUSES = ['Queued', 'Published', 'Rejected'];

// Header fragments, so the form's questions can be reworded or reordered.
const COLS = {
  timestamp:  'timestamp',
  address:    'address of the photo',
  info:       'information about this photo',
  files:      'upload your photo',
  year:       'what year',
  permission: 'permission to share',
};

function doPost(e) {
  let req;
  try { req = JSON.parse(e.postData.contents); } catch (err) { return out_({ error: 'bad_json' }); }
  const token = PropertiesService.getScriptProperties().getProperty('TOKEN');
  if (!token || req.token !== token) return out_({ error: 'unauthorized' });
  try {
    if (req.action === 'list') return out_(list_(req.status || ''));
    if (req.action === 'file') return out_(file_(req.id));
    if (req.action === 'mark') return out_(mark_(req.updates || []));
    return out_({ error: 'unknown_action' });
  } catch (err) {
    return out_({ error: String(err && err.message || err) });
  }
}

function sheet_() {
  return SpreadsheetApp.getActiveSpreadsheet().getSheets()
    .find(s => s.getFormUrl()) || SpreadsheetApp.getActiveSpreadsheet().getSheets()[0];
}

function layout_(sh) {
  const lastCol = sh.getLastColumn();
  const head = sh.getRange(1, 1, 1, lastCol).getValues()[0].map(h => String(h).trim());
  const find = frag => head.findIndex(h => h.toLowerCase().includes(frag));
  const idx = {};
  Object.keys(COLS).forEach(k => { idx[k] = find(COLS[k]); });
  let st = head.indexOf(STATUS_HEADER), nt = head.indexOf(NOTE_HEADER);
  if (st < 0) { st = head.length; sh.getRange(1, st + 1).setValue(STATUS_HEADER); head.push(STATUS_HEADER); }
  if (nt < 0) { nt = head.length; sh.getRange(1, nt + 1).setValue(NOTE_HEADER); head.push(NOTE_HEADER); }
  idx.status = st; idx.note = nt;
  return idx;
}

const fileIds_ = v => (String(v || '').match(/[?&]id=([\w-]{20,})/g) || []).map(m => m.split('=')[1]);

function list_(status) {
  const sh = sheet_();
  const idx = layout_(sh);
  const rows = sh.getDataRange().getValues();
  const tz = Session.getScriptTimeZone();
  const items = [];
  for (let r = 1; r < rows.length; r++) {
    const row = rows[r];
    const ts = row[idx.timestamp];
    if (!ts) continue;
    if (String(row[idx.status] || '') !== status) continue;
    const when = ts instanceof Date ? ts : new Date(ts);
    items.push({
      row: r + 1,
      submitted_at: Utilities.formatDate(when, tz, "yyyy-MM-dd'T'HH:mm:ss"),
      address: idx.address >= 0 ? String(row[idx.address]) : '',
      info: idx.info >= 0 ? String(row[idx.info]) : '',
      year: idx.year >= 0 ? String(row[idx.year]) : '',
      permission: idx.permission >= 0 ? String(row[idx.permission]) : '',
      files: idx.files >= 0 ? fileIds_(row[idx.files]) : [],
    });
  }
  return { items };
}

function file_(id) {
  if (!/^[\w-]{20,}$/.test(id || '')) return { error: 'bad_id' };
  // Only serve files this form collected.
  const sh = sheet_();
  const idx = layout_(sh);
  const linked = sh.getRange(2, idx.files + 1, Math.max(sh.getLastRow() - 1, 1), 1).getValues()
    .some(r => fileIds_(r[0]).indexOf(id) >= 0);
  if (!linked) return { error: 'not_linked' };
  const f = DriveApp.getFileById(id);
  const blob = f.getBlob();
  return { name: f.getName(), mimeType: blob.getContentType(), data: Utilities.base64Encode(blob.getBytes()) };
}

function mark_(updates) {
  const sh = sheet_();
  const idx = layout_(sh);
  let n = 0;
  updates.forEach(u => {
    const row = Number(u.row);
    if (!(row >= 2 && row <= sh.getLastRow())) return;
    if (STATUSES.indexOf(u.status) < 0) return;
    sh.getRange(row, idx.status + 1).setValue(u.status);
    if (u.note != null) sh.getRange(row, idx.note + 1).setValue(String(u.note).slice(0, 500));
    n++;
  });
  return { updated: n };
}

function out_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
