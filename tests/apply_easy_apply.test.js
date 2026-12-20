// node --test tests/apply_easy_apply.test.js
// Upload guard + profile loader of scripts/apply_easy_apply.js (no browser needed).
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const { checkStaged, loadAnswers } = require('../scripts/apply_easy_apply.js');

function sandbox() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'eaa-'));
  const uploads = path.join(dir, 'uploads');
  fs.mkdirSync(uploads);
  process.env.BROWSER_UPLOAD_DIR = uploads;
  return { dir, uploads };
}
function stagedPdf(uploads, body = 'pdf-bytes', kind = 'cv') {
  const sha = crypto.createHash('sha256').update(body).digest('hex').slice(0, 8);
  const file = path.join(uploads, `${kind}_Acme_Engineer_${sha}.pdf`);
  fs.writeFileSync(file, body);
  return file;
}

test('valid staged file passes', () => {
  const { uploads } = sandbox();
  const file = stagedPdf(uploads);
  assert.strictEqual(checkStaged(file).resolved, fs.realpathSync(file));
});

test('file outside the upload dir is refused', () => {
  const { dir, uploads } = sandbox();
  const file = stagedPdf(dir);
  assert.throws(() => checkStaged(file), /Upload only a PDF staged/);
  assert.ok(uploads);
});

test('bad filename is refused', () => {
  const { uploads } = sandbox();
  const file = path.join(uploads, 'resume.pdf');
  fs.writeFileSync(file, 'x');
  assert.throws(() => checkStaged(file), /Upload only a PDF staged/);
});

test('post-stage tamper (sha prefix mismatch) is refused', () => {
  const { uploads } = sandbox();
  const file = stagedPdf(uploads);
  fs.writeFileSync(file, 'tampered');
  assert.throws(() => checkStaged(file), /changed after staging/);
});

test('symlink escaping the upload dir is refused', () => {
  const { dir, uploads } = sandbox();
  const real = stagedPdf(dir);
  const link = path.join(uploads, path.basename(real));
  fs.symlinkSync(real, link);
  assert.throws(() => checkStaged(link), /Upload only a PDF staged/);
});

test('loadAnswers fills known facts and leaves missing ones blank', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'eaa-prof-'));
  const file = path.join(dir, 'profile.json');
  fs.writeFileSync(file, JSON.stringify({ candidate: { location: 'Turin, Italy', phone: '+39 000 0000' } }));
  process.env.PROFILE_PATH = file;
  assert.deepStrictEqual(loadAnswers(), { city: 'Turin', phone: '+39 000 0000', salary: '', years: '', notice: '' });
});
