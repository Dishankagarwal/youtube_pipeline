import {test} from "node:test";
import assert from "node:assert/strict";
import {generateKeyPair, SignJWT} from "jose";
import {handle} from "./gateway.js";

const {privateKey,publicKey} = await generateKeyPair("RS256");
const repo = "Dishankagarwal/storyfoundry-vault";
const claims = {repository:repo, repository_id:"1514814264", repository_visibility:"private",
  ref:"refs/heads/main", event_name:"schedule", workflow_ref:repo+"/.github/workflows/storyfoundry.yml@refs/heads/main",
  iss:"https://token.actions.githubusercontent.com",aud:"storyfoundry-preparation"};
async function issue(overrides={}) {
  return new SignJWT({...claims,...overrides}).setProtectedHeader({alg:"RS256"})
    .setIssuedAt().setExpirationTime("4m").sign(privateKey);
}
const env = {GEMINI_API_KEY:"dummy-secret"};
const path = "/v1beta/models/gemini-3.1-flash-lite:generateContent";
function request(jwt, extra={}, route=path) {
  const body = JSON.stringify({contents:[{parts:[{text:"example"}]}],...extra});
  return new Request("https://example.test"+route,{method:"POST",body,
    headers:{"X-StoryFoundry-Identity":jwt, "Content-Length":String(body.length),"Authorization":"ignored"}});
}
test("only the intended private workflow may call Google",async()=>{
  for (const override of [{repository:"another/vault"},{repository_id:"12"},{repository_visibility:"public"},
    {ref:"refs/heads/branch"},{event_name:"pull_request"},{aud:"other"},{iss:"other"},
    {workflow_ref:"other"},{job_workflow_ref:"other"}]) {
    const res=await handle(request(await issue(override)),env,publicKey);
    assert.ok([401,403].includes(res.status));
  }
  assert.equal((await handle(request(""),env,publicKey)).status,401);
  assert.equal((await handle(request("bad"),env,publicKey)).status,401);
});
test("no alternate tools, routes or parameters",async()=>{
  const token=await issue();
  for (const req of [request(token,{tools:[{}]}),request(token,{},path+"?key=anything"),
    request(token,{},"/v1beta/files"),request(token,{contents:[{parts:[{fileData:{}}]}]})]) {
    assert.ok([400,404].includes((await handle(req,env,publicKey)).status));
  }
});
test("fixed upstream, capped output and sanitized provider errors", async()=>{
  const token=await issue();
  let calls=0;
  const send=async(url,opts)=>{
    calls++;
    assert.equal(url,"https://generativelanguage.googleapis.com"+path);
    assert.equal(opts.headers["x-goog-api-key"],env.GEMINI_API_KEY);
    assert.equal(opts.redirect,"manual");
    assert.equal(Object.keys(opts.headers).length,2);
    assert.equal(JSON.parse(opts.body).generationConfig.candidateCount,1);
    return new Response(env.GEMINI_API_KEY,{status:429});
  };
  const res=await handle(request(token,{generationConfig:{candidateCount:4}}),env,publicKey,send);
  assert.equal(res.status,429);
  const redirect=await handle(request(token),env,publicKey,async()=>Response.redirect("https://example.org/"));
  assert.equal(redirect.status,502);
  assert.equal(redirect.headers.get("location"),null);
  assert.equal(calls,1);
  assert.ok(!(await res.text()).includes(env.GEMINI_API_KEY));
});
