import {createRemoteJWKSet, jwtVerify} from "jose";

const issuer = "https://token.actions.githubusercontent.com";
const audience = "storyfoundry-preparation";
const keys = createRemoteJWKSet(new URL(issuer + "/.well-known/jwks"));
const repo = "Dishankagarwal/storyfoundry-vault";
const ref = "refs/heads/main";
const workflow = repo + "/.github/workflows/storyfoundry.yml@" + ref;
const route = /^\/v1beta\/models\/(gemini-3\.(?:1-flash-lite|5-flash-lite|6-flash|8-flash)):generateContent$/;
const limit = 384 * 1024;

function fail(status) {
  return Response.json({error: {code: status, message: "Request unavailable"}},
    {status, headers: {"Cache-Control": "no-store"}});
}

export async function handle(request, env, keySet = keys, send = fetch) {
  const url = new URL(request.url);
  if (request.method !== "POST" || !route.test(url.pathname) || url.search) return fail(404);
  const token = request.headers.get("X-StoryFoundry-Identity");
  if (!token) return fail(401);
  try {
    const {payload} = await jwtVerify(token, keySet, {
      algorithms: ["RS256"], issuer, audience, requiredClaims: ["exp", "iat"], maxTokenAge: "5m"
    });
    if (payload.repository_id !== "1514814264" || payload.repository !== repo ||
        payload.repository_visibility !== "private" || payload.ref !== ref ||
        payload.workflow_ref !== workflow || (payload.job_workflow_ref && payload.job_workflow_ref !== workflow) ||
        !["schedule", "workflow_dispatch"].includes(payload.event_name)) return fail(403);
  } catch {
    return fail(401);
  }
  if (!env.GEMINI_API_KEY) return fail(503);
  const size = Number(request.headers.get("Content-Length"));
  if (!size || size > limit) return fail(413);
  let body;
  try {
    body = await request.json();
    // Text-only generation. No client-selected tools, file URLs, alternate endpoints or search charges.
    if (!Array.isArray(body.contents) || !body.contents.length ||
        !body.contents.every(c => Array.isArray(c.parts) && c.parts.length &&
          c.parts.every(p => typeof p.text === "string" && Object.keys(p).length === 1)) ||
        Object.keys(body).some(k => !["contents", "generationConfig"].includes(k))) return fail(400);
    const config = body.generationConfig ?? {};
    if (typeof config !== "object" || Array.isArray(config)) return fail(400);
    body.generationConfig = {
      responseMimeType: config.responseMimeType || "text/plain",
      responseJsonSchema: config.responseJsonSchema,
      temperature: config.temperature ?? 0.2,
      maxOutputTokens: Number.isInteger(config.maxOutputTokens) ?
        Math.min(Math.max(1, config.maxOutputTokens), 16384) : 16384,
      candidateCount: 1
    };
  } catch {
    return fail(400);
  }
  try {
    const response = await send("https://generativelanguage.googleapis.com" + url.pathname, {
      method: "POST", redirect: "manual", body: JSON.stringify(body),
      headers: {"Content-Type": "application/json", "x-goog-api-key": env.GEMINI_API_KEY}
    });
    if (!response.ok) return fail(response.status >= 400 ? response.status : 502);
    return new Response(response.body, {headers: {"Content-Type":"application/json", "Cache-Control":"no-store"}});
  } catch {
    return fail(502);
  }
}

export default {fetch: (request, env) => handle(request, env)};
