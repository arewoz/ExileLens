/**
 * HTML for the browser-facing OAuth callback. Every page is a fixed string, except the confirmation page, which also
 * carries two values made by this Worker: the code to compare and a one-time token. No query value, no Patreon data and
 * no identifier is ever echoed into the HTML.
 */

export type PageKind = "linked" | "not_entitled" | "denied" | "expired" | "failed" | "unavailable";

const MESSAGES: Record<PageKind, { status: number; title: string; text: string }> = {
  linked: { status: 200, title: "ExileLens", text: "ExileLens is connected — you can close this tab." },
  not_entitled: {
    status: 200,
    title: "ExileLens",
    text: "Connected, but your membership does not include seamless updates.",
  },
  denied: { status: 200, title: "ExileLens", text: "Linking was cancelled. You can close this tab." },
  expired: { status: 400, title: "ExileLens", text: "This link expired — start again from ExileLens" },
  failed: { status: 502, title: "ExileLens", text: "Something went wrong while connecting. Start again from ExileLens." },
  unavailable: { status: 503, title: "ExileLens", text: "Linking is temporarily unavailable. Try again later." },
};

const CSP = "default-src 'none'; style-src 'unsafe-inline'";

export function htmlPage(kind: PageKind): Response {
  const m = MESSAGES[kind];
  return render(m.status, m.title, `<p>${m.text}</p>`, CSP);
}

/**
 * Shown after the sign-in at Patreon, before the app gets anything. A link session can be started by somebody else, who then
 * sends the Patreon address to the victim; only the person in front of this browser can tell, so the page asks them.
 * `token` is known to this page alone. `userCode` is null for an app version that shows no code.
 */
export function confirmPage(token: string, userCode: string | null): Response {
  const question =
    userCode === null
      ? `<p>Did you click <b>Link Patreon</b> in ExileLens on this PC a moment ago?</p>` +
        `<p>If not, choose Cancel: somebody else may have sent you this link.</p>`
      : `<p>ExileLens on your PC must show this code:</p><p class="code">${userCode}</p>` +
        `<p>If it shows another code or none, or you did not start this in ExileLens, choose Cancel: ` +
        `somebody else may have sent you this link.</p>`;
  const body =
    `<h1>Connect Patreon to ExileLens?</h1>${question}` +
    `<form method="post" action="/v1/patreon/oauth/confirm"><input type="hidden" name="token" value="${token}">` +
    `<button name="decision" value="connect">Connect</button> <button name="decision" value="cancel">Cancel</button></form>`;
  return render(200, "ExileLens", body, `${CSP}; form-action 'self'; frame-ancestors 'none'`);
}

function render(status: number, title: string, content: string, csp: string): Response {
  const body =
    `<!doctype html><html lang="en"><head><meta charset="utf-8">` +
    `<meta name="viewport" content="width=device-width,initial-scale=1">` +
    `<meta name="referrer" content="no-referrer"><title>${title}</title>` +
    `<style>body{font:16px system-ui,sans-serif;margin:3rem auto;max-width:32rem;padding:0 1rem;color:#222}` +
    `h1{font-size:1.25rem}.code{font:700 2rem ui-monospace,Consolas,monospace;letter-spacing:.1em}` +
    `button{font:inherit;padding:.5rem 1.25rem;margin-right:.5rem}` +
    `@media(prefers-color-scheme:dark){body{background:#161616;color:#eee}}</style></head>` +
    `<body>${content}</body></html>`;
  const headers: Record<string, string> = {
    "content-type": "text/html; charset=utf-8",
    "cache-control": "no-store",
    "content-security-policy": csp,
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
  };
  if (status === 503) headers["retry-after"] = "3600";
  return new Response(body, { status, headers });
}
