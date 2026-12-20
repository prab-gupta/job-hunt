// Data source: LinkedIn public "jobs-guest" endpoints. No authentication required.
// Search returns an HTML list of job cards; detail returns a single job's HTML.
// We parse both with regex (the markup is shallow and stable; a full DOM parser
// is unnecessary and node-html-parser has known nesting bugs on LinkedIn cards).

export const SEARCH_URL =
  "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
export const DETAIL_URL =
  "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting"

export function writeError(error: string, code: string): void {
  process.stderr.write(JSON.stringify({ error, code }) + "\n")
}

const UA = "Mozilla/5.0 (compatible; linkedin-search-cli/1.0)"

/** Fetch HTML with exponential backoff on 429/5xx. Returns "" on a 404. */
export async function htmlFetch(url: string): Promise<string> {
  const maxRetries = 6
  let delay = 500
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    const response = await fetch(url, {
      headers: {
        "User-Agent": UA,
        Accept: "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "X-Requested-With": "XMLHttpRequest",
      },
      redirect: "follow",
      signal: AbortSignal.timeout(15000),
    })
    if (response.status === 429 || response.status >= 500) {
      if (attempt === maxRetries) {
        throw new Error(`Request failed: ${response.status} ${response.statusText}`)
      }
      const jitter = Math.floor(Math.random() * 500)
      await new Promise((r) => setTimeout(r, delay + jitter))
      delay = Math.min(delay * 2, 8000)
      continue
    }
    if (response.status === 404) return ""
    if (!response.ok) {
      throw new Error(`Request failed: ${response.status} ${response.statusText}`)
    }
    return response.text()
  }
  throw new Error("Request failed after max retries")
}

export interface JobCard {
  id: string
  title: string
  company: string | null
  companyUrl: string | null
  location: string | null
  date: string | null
  url: string
}

export interface JobDetail extends JobCard {
  description: string | null
  seniority: string | null
  employmentType: string | null
  jobFunction: string | null
  industries: string | null
  /** Pay from the posting's own compensation__salary box only (#941). */
  pay: string | null
  /** Text a human cannot see (#971). Untrusted; reported, never evaluated. */
  hiddenText: string[]
}

/**
 * Extract the inner HTML of a <div> identified by a CSS class name, correctly
 * handling nested <div> elements by tracking tag depth.
 */
export function extractDivContent(html: string, className: string): string | null {
  const escaped = className.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const openRe = new RegExp(`<div[^>]*class="[^"]*${escaped}[^"]*"[^>]*>`, 'i')
  const open = openRe.exec(html)
  if (!open) return null

  let i = open.index + open[0].length
  let depth = 1

  while (depth > 0 && i < html.length) {
    const nextOpen = html.indexOf('<div', i)
    const nextClose = html.indexOf('</div>', i)

    if (nextClose === -1) return null

    if (nextOpen !== -1 && nextOpen < nextClose) {
      depth++
      i = nextOpen + 4
    } else {
      depth--
      i = nextClose + 6
    }
  }

  return html.slice(open.index + open[0].length, i - 6)
}

/**
 * Convert a Unicode code point to a string. Uses `fromCodePoint` (not
 * `fromCharCode`) so supplementary-plane code points (e.g. emoji, U+1F600)
 * decode correctly, and drops out-of-range values instead of throwing.
 */
function numericEntity(cp: number): string {
  return cp >= 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : ""
}

function decodeHtmlEntities(text: string): string {
  return text
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&apos;/g, "'")
    // Numeric character references: decimal (&#233;) and hexadecimal (&#xE9;).
    .replace(/&#(\d+);/g, (_, dec) => numericEntity(parseInt(dec, 10)))
    .replace(/&#[xX]([0-9a-fA-F]+);/g, (_, hex) => numericEntity(parseInt(hex, 16)))
    .replace(/&nbsp;/g, " ")
}

function stripTags(html: string): string {
  return html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim()
}

function clean(html: string): string {
  return decodeHtmlEntities(stripTags(html))
}

// --- hidden-text guard (port of upstream #971; mirrors tools/posting_guard.py) ---
// A posting is untrusted data. Text a human cannot see (display:none,
// visibility:hidden, hidden/aria-hidden, font-size <= 2px, opacity:0, transparent
// colour, zero size + overflow hidden, scale(0), off-screen, inline text/background
// contrast < 1.25:1, HTML comments, invisible Unicode) is removed from the HTML
// before stripTags() runs and reported in hiddenBlocks instead.
// Known miss (as upstream): colours set in external/<style> stylesheets.

type RGB = [number, number, number]
// A Map, not an object: `v in obj` would hit prototype keys like "constructor" / "__proto__".
const NAMED_COLORS = new Map<string, RGB | null>(Object.entries({
  white: [255, 255, 255], black: [0, 0, 0], red: [255, 0, 0], green: [0, 128, 0],
  blue: [0, 0, 255], yellow: [255, 255, 0], gray: [128, 128, 128], grey: [128, 128, 128],
  silver: [192, 192, 192], whitesmoke: [245, 245, 245], snow: [255, 250, 250],
  ivory: [255, 255, 240], ghostwhite: [248, 248, 255], lightgray: [211, 211, 211],
  lightgrey: [211, 211, 211], gainsboro: [220, 220, 220], navy: [0, 0, 128], transparent: null,
} as Record<string, RGB | null>))
const CONTRAST_THRESHOLD = 1.25
const VOID_TAGS = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"])
const DROP_TAGS = new Set(["script", "style", "template", "noscript"])

export function parseColor(value: string | undefined | null): RGB | null {
  const v = (value || "").trim().toLowerCase()
  if (NAMED_COLORS.has(v)) return NAMED_COLORS.get(v)!
  let m = v.match(/^#([0-9a-f]{3,8})$/)
  if (m) {
    const h = m[1]
    if (h.length === 3 || h.length === 4) return [0, 1, 2].map((i) => parseInt(h[i] + h[i], 16)) as RGB
    if (h.length === 6 || h.length === 8) return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)) as RGB
    return null
  }
  m = v.match(/^rgba?\(\s*([\d.]+%?)[\s,]+([\d.]+%?)[\s,]+([\d.]+%?)(?:[\s,/]+[\d.]+%?)?\s*\)$/)
  if (m) {
    return [m[1], m[2], m[3]].map((p) => {
      const n = p.endsWith("%") ? parseFloat(p) * 2.55 : parseFloat(p)
      return Math.max(0, Math.min(255, Math.round(n)))
    }) as RGB
  }
  m = v.match(/^hsla?\(\s*([\d.]+)(?:deg)?[\s,]+([\d.]+)%[\s,]+([\d.]+)%(?:[\s,/]+[\d.]+%?)?\s*\)$/)
  if (m) {
    // CSS Color 4 hsl -> rgb.
    const h = parseFloat(m[1]) % 360, s = Math.min(parseFloat(m[2]), 100) / 100, l = Math.min(parseFloat(m[3]), 100) / 100
    const f = (n: number) => {
      const k = (n + h / 30) % 12
      return Math.round(255 * (l - s * Math.min(l, 1 - l) * Math.max(-1, Math.min(k - 3, 9 - k, 1))))
    }
    return [f(0), f(8), f(4)]
  }
  return null
}

/** First parseable colour in a `background` shorthand ('url(x) #000', gradients, rgb(0, 0, 0)). */
export function shorthandColor(value: string | undefined): RGB | null {
  const v = (value || "").replace(/url\([^)]*\)/gi, " ")
  for (const tok of v.match(/#[0-9a-f]{3,8}\b|(?:rgba?|hsla?)\([^()]*\)|[a-z]+/gi) || []) {
    const rgb = parseColor(tok)
    if (rgb) return rgb
  }
  return null
}

function luminance([r, g, b]: RGB): number {
  const c = (x: number) => {
    const s = x / 255
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
  }
  return 0.2126 * c(r) + 0.7152 * c(g) + 0.0722 * c(b)
}

export function contrastRatio(fg: RGB, bg: RGB): number {
  const [a, b] = [luminance(fg), luminance(bg)].sort((x, y) => y - x)
  return (a + 0.05) / (b + 0.05)
}

function parseAttrs(tag: string): Record<string, string> {
  const out: Record<string, string> = {}
  const re = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g
  let m: RegExpExecArray | null
  const body = tag.replace(/^<\s*[a-zA-Z0-9]+/, "").replace(/\/?>$/, "")
  while ((m = re.exec(body)) !== null) out[m[1].toLowerCase()] = m[2] ?? m[3] ?? m[4] ?? ""
  return out
}

function parseStyle(style: string | undefined): Record<string, string> {
  const out: Record<string, string> = {}
  for (const decl of (style || "").split(";")) {
    const i = decl.indexOf(":")
    if (i > 0) out[decl.slice(0, i).trim().toLowerCase()] = decl.slice(i + 1).replace(/!important/i, "").trim().toLowerCase()
  }
  return out
}

function num(v: string | undefined): number | null {
  const m = (v || "").match(/^(-?[\d.]+)\s*(px|em|rem|pt|%)?$/)
  return m ? parseFloat(m[1]) : null
}

/** Alpha of a CSS colour (1 when absent/unknown); 0 for transparent. */
function alpha(value: string | undefined): number {
  const v = (value || "").trim().toLowerCase()
  if (v === "transparent") return 0
  const h = v.match(/^#([0-9a-f]{4}|[0-9a-f]{8})$/)?.[1]
  if (h) return parseInt(h.length === 4 ? h[3] + h[3] : h.slice(6), 16) / 255
  const m = v.match(/^rgba?\(.*[\s,/](\d*\.?\d+)(%?)\s*\)$/)
  if (m && (v.match(/\d*\.?\d+/g) || []).length === 4) return parseFloat(m[1]) / (m[2] ? 100 : 1)
  return 1
}

const FONT_PX: Record<string, number> = { px: 1, pt: 4 / 3, em: 16, rem: 16, "%": 0.16, "": 1 }

function fontPx(v: string | undefined): number | null {
  const m = (v || "").match(/^(\d*\.?\d+)\s*(px|pt|em|rem|%)?$/)
  return m ? parseFloat(m[1]) * FONT_PX[m[2] || ""] : null
}

function hiddenReason(tag: string, attrs: Record<string, string>, css: Record<string, string>): string | null {
  if ("hidden" in attrs) return "hidden_attr"
  if ((attrs["aria-hidden"] || "").toLowerCase() === "true") return "aria_hidden"
  if (css["display"] === "none") return "display_none"
  if (css["visibility"] === "hidden" || css["visibility"] === "collapse") return "visibility_hidden"
  const size = fontPx(css["font-size"])
  if (size !== null && size <= 0) return "font_size_zero"
  if (size !== null && size <= 2) return "font_size_tiny"
  if (alpha(css["color"] || (tag === "font" ? attrs["color"] : "")) <= 0.01) return "transparent_text"
  const overflow = ["overflow", "overflow-x", "overflow-y"].map((k) => css[k] || "").join(" ")
  if (overflow.includes("hidden") || overflow.includes("clip")) {
    for (const p of ["width", "height", "max-width", "max-height"]) {
      const n = num(css[p])
      if (n !== null && n <= 0) return "zero_size"
    }
  }
  for (const sm of (css["transform"] || "").matchAll(/scale(?:x|y|3d)?\(([^)]*)\)/g)) {
    if ((sm[1].match(/-?\d*\.?\d+/g) || []).slice(0, 2).some((n) => Math.abs(parseFloat(n)) <= 0.01)) return "scale_zero"
  }
  const op = num(css["opacity"])
  if (op !== null && op <= 0.01) return "opacity_zero"
  for (const p of ["left", "top", "right", "text-indent", "margin-left"]) {
    const n = num(css[p])
    if (n !== null && n <= -500) return "offscreen"
  }
  if ((css["clip"] || "").replace(/\s/g, "").startsWith("rect(0") || (css["clip-path"] || "").includes("inset(50%")) return "offscreen"
  return null
}

export interface HiddenBlock {
  reason: string
  text: string
}

interface Frame {
  tag: string
  fg: RGB
  bg: RGB
  hidden: boolean
  dropped: boolean
}

// Tag chars (ASCII smuggling), zero-width, bidi overrides/isolates, word joiners, BOM.
// ponytail: ZWJ/ZWNJ go too (emoji / Persian joins lose the joiner); allowlist in context if needed.
const INVISIBLE = "[\\u{E0000}-\\u{E007F}\\u200B-\\u200F\\u202A-\\u202E\\u2060-\\u2064\\u2066-\\u2069\\uFEFF]"
const INVISIBLE_RE = new RegExp(INVISIBLE, "gu")
const isInvisible = (cp: number) => new RegExp(`^${INVISIBLE}$`, "u").test(String.fromCodePoint(cp))

/** Remove hidden elements (with their tags, so <div> nesting stays balanced). */
export function stripHidden(rawHtml: string): { html: string; hiddenBlocks: HiddenBlock[] } {
  const out: string[] = []
  const hiddenBlocks: HiddenBlock[] = []
  // Invisible code points (literal or as numeric entities) are removed before parsing.
  const removed: string[] = []
  const html = rawHtml
    .replace(/&#(?:[xX]([0-9a-fA-F]+)|(\d+));/g, (ent, hex, dec) => {
      const cp = hex ? parseInt(hex, 16) : parseInt(dec, 10)
      return cp <= 0x10ffff && isInvisible(cp) ? String.fromCodePoint(cp) : ent
    })
    .replace(INVISIBLE_RE, (c) => {
      const cp = c.codePointAt(0)!
      removed.push(cp >= 0xe0020 && cp <= 0xe007e ? String.fromCharCode(cp - 0xe0000) : `\\u${cp.toString(16).padStart(4, "0")}`)
      return ""
    })
  if (removed.length) hiddenBlocks.push({ reason: "invisible_unicode", text: removed.join("") })
  const stack: Frame[] = [{ tag: "#root", fg: [0, 0, 0], bg: [255, 255, 255], hidden: false, dropped: false }]
  let open: { reason: string; text: string; depth: number } | null = null
  const tokenRe = /<!--[\s\S]*?-->|<\/?[a-zA-Z][^>]*>|[^<]+|</g
  const pop = () => {
    if (open && stack.length === open.depth) {
      const text = decodeHtmlEntities(open.text).replace(/\s+/g, " ").trim()
      if (text) hiddenBlocks.push({ reason: open.reason, text })
      open = null
    }
    stack.pop()
  }
  let m: RegExpExecArray | null
  while ((m = tokenRe.exec(html)) !== null) {
    const tok = m[0]
    const top = stack[stack.length - 1]
    if (tok.startsWith("<!--")) {
      const text = tok.slice(4, -3).replace(/\s+/g, " ").trim()
      if (text) hiddenBlocks.push({ reason: "comment", text })
      continue
    }
    const closing = tok.match(/^<\/\s*([a-zA-Z0-9]+)/)
    if (closing) {
      const tag = closing[1].toLowerCase()
      const idx = stack.map((f) => f.tag).lastIndexOf(tag)
      if (idx > 0) {
        const visible = !stack[idx].hidden && !stack[idx].dropped
        while (stack.length > idx) pop()
        if (visible) out.push(tok)
      } else if (!top.hidden && !top.dropped) {
        out.push(tok)
      }
      continue
    }
    const opening = tok.match(/^<\s*([a-zA-Z0-9]+)/)
    if (opening) {
      const tag = opening[1].toLowerCase()
      if (top.hidden || top.dropped) {
        if (!VOID_TAGS.has(tag) && !tok.endsWith("/>")) stack.push({ ...top, tag })
        continue
      }
      if (VOID_TAGS.has(tag) || tok.endsWith("/>")) {
        out.push(tok)
        continue
      }
      const attrs = parseAttrs(tok)
      const css = parseStyle(attrs["style"])
      const fg = parseColor(css["color"] ?? (tag === "font" ? attrs["color"] : undefined)) ?? top.fg
      const bg = parseColor(css["background-color"]) ?? shorthandColor(css["background"]) ??
        parseColor(attrs["bgcolor"]) ?? top.bg
      const dropped = DROP_TAGS.has(tag)
      let reason = dropped ? null : hiddenReason(tag, attrs, css)
      if (!reason && !dropped && contrastRatio(fg, bg) < CONTRAST_THRESHOLD) reason = "low_contrast"
      stack.push({ tag, fg, bg, hidden: !!reason, dropped })
      if (reason) open = { reason, text: "", depth: stack.length }
      else if (!dropped) out.push(tok)
      continue
    }
    if (top.dropped) continue
    if (top.hidden) {
      if (open) open.text += " " + tok
    } else {
      out.push(tok)
    }
  }
  while (stack.length > 1) pop()
  return { html: out.join(""), hiddenBlocks }
}

/** #941: pay comes only from the posting's own compensation__salary box. */
export function parsePay(html: string): string | null {
  const m = html.match(/<[a-z0-9]+[^>]*class="(?:[^"]*\s)?compensation__salary(?=[\s"])[^"]*"[^>]*>([\s\S]*?)<\//i)
  return m ? clean(m[1]) || null : null
}

/** Parse the job ID out of a LinkedIn job-view URL or URN. */
function idFromUrl(url: string): string | null {
  const m = url.match(/-(\d{6,})(?:\?|$)/) || url.match(/(\d{6,})/)
  return m ? m[1] : null
}

/**
 * Parse the search response: a flat list of <li> job cards. We split on the
 * job-posting URN and parse each chunk independently so one malformed card
 * cannot break the rest.
 */
export function parseJobCards(rawHtml: string): JobCard[] {
  const html = stripHidden(rawHtml).html
  const results: JobCard[] = []
  const chunks = html.split(/data-entity-urn="urn:li:jobPosting:/).slice(1)

  for (const chunk of chunks) {
    const idMatch = chunk.match(/^(\d+)/)
    if (!idMatch) continue
    const id = idMatch[1]

    // Full link + title (title lives in the sr-only span or the <h3> title).
    const linkMatch = chunk.match(/class="base-card__full-link[^"]*"[^>]*href="([^"]+)"/i)
    const url = linkMatch ? decodeHtmlEntities(linkMatch[1]).split("?")[0] : ""

    let title: string | null = null
    const h3 = chunk.match(/class="base-search-card__title"[^>]*>([\s\S]*?)<\/h3>/i)
    if (h3) title = clean(h3[1])
    if (!title) {
      const sr = chunk.match(/class="sr-only"[^>]*>([\s\S]*?)<\/span>/i)
      if (sr) title = clean(sr[1])
    }
    if (!title) continue

    // Company (subtitle <h4> with optional inner <a>).
    let company: string | null = null
    let companyUrl: string | null = null
    const sub = chunk.match(/class="base-search-card__subtitle"[^>]*>([\s\S]*?)<\/h4>/i)
    if (sub) {
      const a = sub[1].match(/href="([^"]+)"/i)
      if (a) companyUrl = decodeHtmlEntities(a[1]).split("?")[0]
      company = clean(sub[1]) || null
    }

    // Location + date.
    const loc = chunk.match(/class="job-search-card__location"[^>]*>([\s\S]*?)<\/span>/i)
    const location = loc ? clean(loc[1]) || null : null
    const dt = chunk.match(/class="job-search-card__listdate[^"]*"[^>]*datetime="([^"]+)"/i)
    const date = dt ? dt[1] : null

    results.push({
      id,
      title,
      company,
      companyUrl,
      location,
      date,
      url: url || `https://www.linkedin.com/jobs/view/${id}`,
    })
  }

  return results
}

/** Parse the single-job detail page. */
export function parseJobDetail(rawHtml: string, id: string): JobDetail {
  // Hidden text is removed before any stripTags()/clean() sees the markup (#971).
  const { html, hiddenBlocks } = stripHidden(rawHtml)
  const title = html.match(
    /class="(?:top-card-layout__title|topcard__title)[^"]*"[^>]*>([\s\S]*?)<\/h[12]>/i,
  )?.[1]
  const orgMatch = html.match(
    /class="topcard__org-name-link[^"]*"[^>]*href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/i,
  )
  const company = orgMatch ? clean(orgMatch[2]) || null : null
  const companyUrl = orgMatch ? decodeHtmlEntities(orgMatch[1]).split("?")[0] : null

  const locMatch = html.match(
    /class="topcard__flavor topcard__flavor--bullet"[^>]*>([\s\S]*?)<\/span>/i,
  )
  const location = locMatch ? clean(locMatch[1]) || null : null

  // Rich description block. Keep paragraph/line breaks as newlines.
  let description: string | null = null
  const descHtml =
    extractDivContent(html, "show-more-less-html__markup") ??
    extractDivContent(html, "description__text")
  if (descHtml) {
    const withBreaks = descHtml
      .replace(/<\s*br\s*\/?>/gi, "\n")
      .replace(/<\/(p|li|ul|ol|div|h\d)>/gi, "\n")
    description = decodeHtmlEntities(stripTags(withBreaks)).replace(/\n{3,}/g, "\n\n").trim() || null
  }

  // Job-criteria items: subheader label -> text value.
  const criteria: Record<string, string> = {}
  const itemRe =
    /class="description__job-criteria-subheader"[^>]*>([\s\S]*?)<\/h3>[\s\S]*?class="description__job-criteria-text[^"]*"[^>]*>([\s\S]*?)<\/span>/gi
  let cm: RegExpExecArray | null
  while ((cm = itemRe.exec(html)) !== null) {
    criteria[clean(cm[1]).toLowerCase()] = clean(cm[2])
  }

  return {
    id,
    title: title ? clean(title) : "(untitled)",
    company,
    companyUrl,
    location,
    date: null,
    url: `https://www.linkedin.com/jobs/view/${id}`,
    description,
    seniority: criteria["seniority level"] ?? null,
    employmentType: criteria["employment type"] ?? null,
    jobFunction: criteria["job function"] ?? null,
    industries: criteria["industries"] ?? null,
    pay: parsePay(html),
    hiddenText: hiddenBlocks.map((b) => b.text),
  }
}

/** Convert a job-age in days to LinkedIn's f_TPR seconds value. */
export function jobageToTPR(days: number): string | null {
  if (!days || days <= 0 || days >= 9999) return null
  return `r${days * 86400}`
}

/** Convert a job-age in minutes to LinkedIn's f_TPR seconds value (sub-day precision). */
export function minutesToTPR(minutes: number): string | null {
  if (!minutes || minutes <= 0) return null
  return `r${minutes * 60}`
}

/** Workplace-type flag: on-site=1, remote=2, hybrid=3. */
export function workTypeFlag(mode: string | undefined): string | null {
  switch ((mode || "").toLowerCase()) {
    case "remote":
      return "2"
    case "hybrid":
      return "3"
    case "onsite":
    case "on-site":
      return "1"
    default:
      return null
  }
}
