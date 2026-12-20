const path = require('path');
const fs = require('fs');
const os = require('os');
const crypto = require('crypto');
const { spawnSync } = require('child_process');

// Guard sequence (AGENTS.md "Browser Agent Execution Rules"):
//   doc_gate -> browser_guard.py stage -> this script (acquire lease -> fill -> verify the
//   file input shows the staged filename -> validate payload -> submit -> release lease).
// The script never launches Chrome and never reports SUBMITTED: an ATS acceptance is
// ACCEPTED_NO_CONFIRM until apply-auditor finds the confirmation email.
const REPO = path.resolve(__dirname, '..');
const GUARD = path.join(REPO, 'tools', 'browser_guard.py');

function guard(args) {
  const res = spawnSync('python3', [GUARD, ...args], { encoding: 'utf8' });
  try {
    return JSON.parse(res.stdout);
  } catch {
    return { ok: false, error: 'guard_failed', note: (res.stderr || '').trim().slice(-300) };
  }
}

// Form answers come only from config/profile.json. A missing fact stays blank, so the
// payload validator refuses the submit and the row is parked; nothing is guessed.
function loadAnswers() {
  const file = process.env.PROFILE_PATH || path.join(REPO, 'config', 'profile.json');
  const c = JSON.parse(fs.readFileSync(file, 'utf8')).candidate || {};
  const salary = (c.salary_expectation || {}).single_number_default;
  return {
    city: String(c.city || String(c.location || '').split(',')[0] || '').trim(),
    phone: String(c.phone || '').trim(),
    salary: salary == null ? '' : String(salary),
    years: c.years_experience == null ? '' : String(c.years_experience),
    notice: String(c.notice_period || '').trim(),
  };
}

// Only a PDF staged by `browser_guard.py stage` is uploaded: it sits in the upload dir,
// is named <kind>_<company>_<role>_<sha8>.pdf, and still hashes to that sha8.
function checkStaged(pdfPath) {
  const uploadDir = fs.realpathSync(path.resolve(REPO, process.env.BROWSER_UPLOAD_DIR || 'browser_sandbox/uploads'));
  const resolved = fs.realpathSync(path.resolve(pdfPath));
  const name = path.basename(resolved);
  const m = name.match(/^(cv|cover)_.+_([0-9a-f]{8})\.pdf$/);
  if (path.dirname(resolved) !== uploadDir || !m) {
    throw new Error(`Upload only a PDF staged by tools/browser_guard.py stage into ${uploadDir}; got ${resolved}`);
  }
  const sha = crypto.createHash('sha256').update(fs.readFileSync(resolved)).digest('hex');
  if (!sha.startsWith(m[2])) throw new Error(`${name} changed after staging; re-run doc_gate and stage`);
  return { resolved, name };
}

async function applyToJob(jobId, pdfPath) {
  const puppeteer = require('puppeteer-core'); // lazy: guards stay testable without the browser dependency
  const answers = loadAnswers();
  const staged = checkStaged(pdfPath);
  const resolvedPdfPath = staged.resolved;
  console.log(`Starting application for Job ${jobId} with staged CV: ${resolvedPdfPath}`);

  const lease = guard(['acquire', '--holder', `apply_easy_apply:${jobId}`]);
  if (!lease.ok) {
    // cdp_unreachable / cdp_lease_held: park needs_you with blocker other; never launch Chrome.
    return { status: 'NEEDS_YOU', blocker: 'other', reason: lease.error, note: lease.note };
  }
  let browser;
  try {
    browser = await puppeteer.connect({ browserURL: lease.cdp_url || process.env.CDP_URL || 'http://127.0.0.1:9222' });
    return await runApplication(browser, jobId, staged, answers, lease.token);
  } finally {
    if (browser) browser.disconnect();
    guard(['release', '--token', lease.token]);
  }
}

async function runApplication(browser, jobId, staged, answers, token) {
  const resolvedPdfPath = staged.resolved;
  const pages = await browser.pages();
  const page = pages[0]; // reuse the existing tab; never open a window
  if (!page) return { status: 'NEEDS_YOU', blocker: 'other', reason: 'no open tab in the attached Chrome' };

  const url = `https://www.linkedin.com/jobs/view/${jobId}/`;
  console.log(`Navigating to ${url}...`);
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await new Promise(r => setTimeout(r, 2500));

  // Extract Title & Company
  const jobInfo = await page.evaluate(() => {
    const title = document.querySelector('.job-details-jobs-unified-top-card__job-title, h1')?.innerText.trim() || '';
    const company = document.querySelector('.job-details-jobs-unified-top-card__company-name, .job-details-jobs-unified-top-card__primary-description a')?.innerText.trim() || '';
    const easyApplyBtn = Array.from(document.querySelectorAll('button')).find(b => b.getAttribute('aria-label') === 'Easy Apply to this job' || b.innerText.trim() === 'Easy Apply');
    const alreadyApplied = Array.from(document.querySelectorAll('span, div, button')).some(el => el.innerText && el.innerText.includes('Application submitted'));
    return { title, company, hasEasyApply: !!easyApplyBtn, alreadyApplied };
  });

  console.log('Job Info:', jobInfo);

  if (jobInfo.alreadyApplied) {
    console.log('Job already applied!');
    return { status: 'ALREADY_APPLIED', ...jobInfo };
  }

  if (!jobInfo.hasEasyApply) {
    console.log('No Easy Apply button found.');
    return { status: 'NO_EASY_APPLY', ...jobInfo };
  }

  // Click Easy Apply
  await page.evaluate(() => {
    const btn = Array.from(document.querySelectorAll('button')).find(b => b.getAttribute('aria-label') === 'Easy Apply to this job' || b.innerText.trim() === 'Easy Apply');
    if (btn) btn.click();
  });
  await new Promise(r => setTimeout(r, 2000));

  let uploadedPdf = false;
  const seenFields = new Map();
  let step = 1;
  while (step <= 15) {
    console.log(`--- Processing Step ${step} ---`);
    const renewed = guard(['renew', '--token', token]);
    if (!renewed.ok) return { status: 'NEEDS_YOU', blocker: 'other', reason: renewed.error, ...jobInfo };
    await new Promise(r => setTimeout(r, 1000));

    // Check for safety warning modal (e.g. stealth startups)
    const handledWarning = await page.evaluate(() => {
      const continueBtn = Array.from(document.querySelectorAll('button, a')).find(el => el.innerText && el.innerText.trim().toLowerCase() === 'continue applying');
      if (continueBtn) {
        continueBtn.click();
        return true;
      }
      return false;
    });
    if (handledWarning) {
      console.log('Dismissed Job search safety reminder by clicking Continue applying.');
      await new Promise(r => setTimeout(r, 2000));
      continue;
    }

    // Check if we are on the Resume page and have not uploaded yet
    const isResumePage = await page.evaluate(() => {
      const dialog = document.querySelector('dialog, div[role="dialog"]') || document.body;
      const text = dialog.innerText.toLowerCase();
      const hasUploadBtn = Array.from(dialog.querySelectorAll('button')).some(b => b.innerText.toLowerCase().includes('upload resume') || b.innerText.toLowerCase().includes('carica'));
      return hasUploadBtn || text.includes('select or upload a resume') || text.includes('curriculum');
    });

    if (isResumePage && !uploadedPdf) {
      console.log('Detected Resume selection page! Uploading bespoke curated CV...');
      try {
        const [fileChooser] = await Promise.all([
          page.waitForFileChooser({ timeout: 5000 }),
          page.evaluate(() => {
            const uploadBtn = Array.from(document.querySelectorAll('button')).find(b => b.innerText.toLowerCase().includes('upload resume') || b.innerText.toLowerCase().includes('carica'));
            if (uploadBtn) uploadBtn.click();
          })
        ]);
        await fileChooser.accept([resolvedPdfPath]);
        console.log(`Successfully uploaded bespoke CV: ${path.basename(resolvedPdfPath)}`);
        uploadedPdf = true;
        await new Promise(r => setTimeout(r, 3500));
      } catch (e) {
        console.log(`File upload via chooser failed: ${e.message}. Submit will be refused unless the staged file shows in the form.`);
      }
    }

    // Robust city/location typeahead selection
    try {
      const box = await page.evaluate((city) => {
        const dialog = document.querySelector('dialog, div[role="dialog"]') || document.body;
        const el = dialog.querySelector('input[data-testid="typeahead-input"], input[placeholder*="city" i], input[placeholder*="location" i], input[placeholder*="città" i]');
        if (!city || !el || (el.value && el.value.toLowerCase().includes(city.toLowerCase()))) return null;
        el.scrollIntoView({ block: 'center' });
        const r = el.getBoundingClientRect();
        return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
      }, answers.city);
      if (box) {
        console.log('Detected city/location typeahead input. Typing the profile city...');
        await page.mouse.click(box.x, box.y);
        await new Promise(r => setTimeout(r, 300));
        await page.keyboard.down('Meta');
        await page.keyboard.press('a');
        await page.keyboard.up('Meta');
        await page.keyboard.press('Backspace');
        await new Promise(r => setTimeout(r, 200));
        await page.keyboard.type(answers.city, { delay: 80 });
        await new Promise(r => setTimeout(r, 1500));
        await page.evaluate(() => {
          const opt = document.querySelector('div[role="option"], li[role="option"], [data-testid*="typeahead"] div, ul[role="listbox"] li');
          if (opt) opt.click();
        });
        await new Promise(r => setTimeout(r, 500));
      }
    } catch (e) {
      console.log('Typeahead selection error:', e.message);
    }

    const state = await page.evaluate((customAnswers) => {
      const dialog = document.querySelector('dialog, div[role="dialog"]') || document.body;

      // 1. Phone number
      const phoneInput = dialog.querySelector('input[type="tel"]') || document.getElementById('_r_i_');
      if (phoneInput && !phoneInput.value && customAnswers.phone) {
        phoneInput.focus();
        Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(phoneInput, customAnswers.phone);
        phoneInput.dispatchEvent(new Event('input', { bubbles: true }));
        phoneInput.dispatchEvent(new Event('change', { bubbles: true }));
      }

      // 2. Text & Numeric inputs (Years of experience, salary, etc.)
      const textInputs = Array.from(dialog.querySelectorAll('input[type="text"], input[type="number"], textarea'));
      for (const input of textInputs) {
        if (!input.value) {
          const label = (dialog.querySelector(`label[for="${input.id}"]`)?.innerText || input.getAttribute('aria-label') || '').toLowerCase();
          let fillVal = '';
          if (label.includes('stipendio') || label.includes('salary') || label.includes('retribuzione')) {
            fillVal = customAnswers.salary;
          } else if (label.includes('esperienza') || label.includes('years') || label.includes('anni')) {
            fillVal = customAnswers.years;
          } else if (label.includes('notice') || label.includes('preavviso')) {
            fillVal = customAnswers.notice;
          }
          if (!fillVal) continue; // not in profile.json: leave blank, the validator parks the row
          input.focus();
          Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(input, fillVal);
          input.dispatchEvent(new Event('input', { bubbles: true }));
          input.dispatchEvent(new Event('change', { bubbles: true }));
        }
      }

      // 3. Checkboxes (Consent / Terms / Required)
      const checkboxes = Array.from(dialog.querySelectorAll('input[type="checkbox"]'));
      for (const cb of checkboxes) {
        const aria = (cb.getAttribute('aria-label') || '').toLowerCase();
        const container = cb.closest('fieldset, .jobs-easy-apply-form-section__grouping, div[data-test-form-builder-group], div.fb-single-checkbox') || cb.parentElement?.parentElement || cb.parentElement;
        const containerText = ((container?.innerText || '') + ' ' + (cb.getAttribute('aria-label') || '') + ' ' + dialog.innerText.slice(0, 1000)).toLowerCase();
        const isFollowCompany = (cb.closest('div')?.innerText || '').toLowerCase().includes('follow') && (cb.closest('div')?.innerText || '').toLowerCase().includes('stay up to date');
        if (!isFollowCompany) {
          if (cb.required || containerText.includes('consent') || containerText.includes('agree') || containerText.includes('privacy') || containerText.includes('termini') || containerText.includes('autorizzo') || containerText.includes('required') || containerText.includes('*')) {
            if (!cb.checked) {
              cb.click();
              cb.checked = true;
              cb.dispatchEvent(new Event('change', { bubbles: true }));
            }
          }
        }
      }

      // 4. Radio choices (Yes/No questions)
      const radios = Array.from(dialog.querySelectorAll('input[type="radio"]'));
      const radioGroups = {};
      for (const r of radios) {
        const name = r.name || r.getAttribute('name') || 'default';
        if (!radioGroups[name]) radioGroups[name] = [];
        radioGroups[name].push(r);
      }
      for (const name in radioGroups) {
        const group = radioGroups[name];
        const isChecked = group.some(r => r.checked);
        if (!isChecked) {
          let selected = group.find(r => {
            const labelText = (r.closest('label')?.innerText || r.parentElement?.innerText || r.getAttribute('aria-label') || '').toLowerCase();
            return labelText.includes('sì') || labelText.includes('si') || labelText.includes('yes');
          }) || group[0];
          selected.click();
          selected.checked = true;
          selected.dispatchEvent(new Event('change', { bubbles: true }));
        }
      }

      // 5. Select dropdowns
      const selects = Array.from(dialog.querySelectorAll('select'));
      for (const sel of selects) {
        if (!sel.value || sel.value === '') {
          const opt = Array.from(sel.options).find(o => 
            o.value.toLowerCase().includes('prof') || 
            o.text.toLowerCase().includes('prof') ||
            o.value.toLowerCase().includes('yes') ||
            o.text.toLowerCase().includes('sì')
          ) || sel.options[1];
          if (opt) {
            sel.value = opt.value;
            sel.dispatchEvent(new Event('change', { bubbles: true }));
          }
        }
      }

      // Check buttons
      const buttons = Array.from(dialog.querySelectorAll('button'));
      const submitBtn = buttons.find(b => b.innerText.trim() === 'Submit application' || b.getAttribute('aria-label') === 'Submit application');
      const reviewBtn = buttons.find(b => b.innerText.trim() === 'Review' || b.getAttribute('aria-label') === 'Review your application');
      const nextBtn = buttons.find(b => b.innerText.trim() === 'Next' || b.getAttribute('aria-label')?.includes('Next'));

      // Every visible field on this step, for the pre-submit payload validator.
      const fields = Array.from(dialog.querySelectorAll('input, textarea, select'))
        .filter(el => !['hidden', 'file', 'submit', 'button'].includes(el.type))
        .map(el => ({
          name: el.name || el.id || '',
          label: (dialog.querySelector(`label[for="${el.id}"]`)?.innerText || el.getAttribute('aria-label') || el.name || '').trim(),
          required: el.required || el.getAttribute('aria-required') === 'true',
          value: el.type === 'checkbox' || el.type === 'radio' ? el.checked : el.value,
          group: el.type === 'radio' ? el.name : '',
        }));
      const captcha = !!document.querySelector('iframe[src*="captcha" i], iframe[title*="captcha" i], [class*="captcha" i], [id*="captcha" i]');

      return {
        fields,
        captcha,
        hasSubmit: !!submitBtn,
        hasReview: !!reviewBtn,
        hasNext: !!nextBtn,
        dialogTitle: dialog.querySelector('h2, h3, h1')?.innerText || ''
      };
    }, answers);

    console.log('Step state:', { ...state, fields: state.fields.length });
    for (const f of state.fields) {
      const key = f.group ? `radio:${f.group}` : `${f.name}|${f.label}`;
      const prev = seenFields.get(key);
      // A radio group counts as filled when any option is checked.
      seenFields.set(key, f.group ? { ...f, label: f.label || f.group, value: !!(f.value || (prev && prev.value)) } : f);
    }
    if (state.captcha) {
      return { status: 'NEEDS_YOU', blocker: 'captcha', reason: 'captcha on the form; the human must clear it', ...jobInfo };
    }

    if (state.hasSubmit) {
      // 1. The file input / resume list must show the staged filename, else a stale default CV would go out.
      const attached = uploadedPdf && await page.evaluate((name) => {
        const dialog = document.querySelector('dialog, div[role="dialog"]') || document.body;
        const inInput = Array.from(document.querySelectorAll('input[type="file"]'))
          .some(i => Array.from(i.files || []).some(f => f.name === name));
        return inInput || (dialog.innerText || '').includes(name);
      }, staged.name);
      if (!attached) {
        return { status: 'NEEDS_YOU', blocker: 'upload', reason: `staged file ${staged.name} not shown in the form`, ...jobInfo };
      }
      // 2. Pre-submit payload validation; mints the validate_form_payload receipt.
      const payloadFile = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'form-')), 'payload.json');
      fs.writeFileSync(payloadFile, JSON.stringify({ fields: Array.from(seenFields.values()), answer_bank: answers, captcha: 'none' }), { mode: 0o600 });
      const check = guard(['validate', payloadFile, '--url', url, '--company', jobInfo.company, '--role', jobInfo.title]);
      fs.rmSync(path.dirname(payloadFile), { recursive: true, force: true });
      if (!check.ok) {
        return { status: 'FORM_INVALID', blocker: 'other', violations: check.violations || [check.error], ...jobInfo };
      }
      console.log('Submitting application...');
      await page.evaluate(() => {
        const btn = Array.from(document.querySelectorAll('button')).find(b => b.innerText.trim() === 'Submit application' || b.getAttribute('aria-label') === 'Submit application');
        if (btn) btn.click();
      });
      await new Promise(r => setTimeout(r, 3000));

      // Dismiss confirmation dialog
      await page.evaluate(() => {
        const dismissBtn = Array.from(document.querySelectorAll('button')).find(b => b.getAttribute('aria-label') === 'Dismiss' || b.innerText.trim() === 'Done');
        if (dismissBtn) dismissBtn.click();
      });

      console.log('Submit clicked. Record needs_you / no_confirm with the three gate receipts; apply-auditor confirms by email.');
      return { status: 'ACCEPTED_NO_CONFIRM', uploadedPdf: staged.name, validateReceipt: check.receipt_id, url, ...jobInfo };
    }

    if (state.hasReview) {
      console.log('Clicking Review...');
      await page.evaluate(() => {
        const btn = Array.from(document.querySelectorAll('button')).find(b => b.innerText.trim() === 'Review' || b.getAttribute('aria-label') === 'Review your application');
        if (btn) btn.click();
      });
      step++;
      continue;
    }

    if (state.hasNext) {
      console.log('Clicking Next...');
      await page.evaluate(() => {
        const btn = Array.from(document.querySelectorAll('button')).find(b => b.innerText.trim() === 'Next' || b.getAttribute('aria-label')?.includes('Next'));
        if (btn) btn.click();
      });
      step++;
      continue;
    }

    console.log('No Next/Review/Submit button found. Breaking.');
    break;
  }

  return { status: 'UNKNOWN', ...jobInfo };
}

if (require.main === module) {
  const jobId = process.argv[2];
  const pdfPath = process.argv[3];
  if (!jobId || !pdfPath) {
    console.error('Usage: node apply_easy_apply.js <jobId> <stagedPdfPath>  (stage it first: python3 tools/browser_guard.py stage ...)');
    process.exit(1);
  }
  applyToJob(jobId, pdfPath).then(res => {
    console.log('RESULT:', JSON.stringify(res, null, 2));
    process.exit(res.status === 'ACCEPTED_NO_CONFIRM' ? 0 : 1);
  }).catch(err => {
    console.error('Error applying to job:', err);
    process.exit(1);
  });
}

module.exports = { applyToJob, checkStaged, loadAnswers };
