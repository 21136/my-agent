import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";

const review = await import("../src/shells/unified/external-handoff-review.ts").catch(() => ({}));
const PREFIX = "MY_AGENT_EXTERNAL_HANDOFF_REVIEW_V1\n";
const payload = {
  commit: "0123456789abcdef0123456789abcdef01234567",
  title: "<img src=x onerror=alert(1)>演化交接标题",
  check: "isolated_syntax_only",
  files: [
    { path: "src/new.ts", operation: "added", diff: "--- /dev/null\n+++ b/src/new.ts\n+<script>alert(1)</script>" },
    { path: "src/old.ts", operation: "modified", diff: "--- a/src/old.ts\n+++ b/src/old.ts\n@@ -1 +1 @@\n-old\n+new" },
  ],
};

const encoded = (value = payload) => PREFIX + JSON.stringify(value);

test("external handoff parser accepts only the marked exact review contract", () => {
  assert.equal(typeof review.parseExternalHandoffReview, "function");
  assert.equal(review.parseExternalHandoffReview(encoded()).commit, payload.commit);
  assert.equal(review.parseExternalHandoffReview(JSON.stringify(payload)), null);
  assert.equal(review.parseExternalHandoffReview(encoded({ ...payload, check: "full_tests" })), null);
  assert.equal(review.parseExternalHandoffReview(encoded({ ...payload, commit: "ABCDEF" })), null);
  assert.equal(review.parseExternalHandoffReview(encoded({ ...payload, files: Array.from({ length: 65 }, (_, i) => ({ ...payload.files[0], path: `src/${i}.ts` })) })), null);
  assert.equal(review.parseExternalHandoffReview(encoded({ ...payload, files: [{ ...payload.files[0], path: "../secret.ts" }] })), null);
  assert.equal(review.parseExternalHandoffReview(encoded({ ...payload, extra: true })), null);
  assert.equal(review.parseExternalHandoffReview(encoded({ ...payload, files: [{ ...payload.files[0], operation: "deleted" }] })), null);
  assert.equal(review.parseExternalHandoffReview(PREFIX + '{"commit":"x"} trailing'), null);
});

test("review card escapes untrusted title/path/diff and retains every full diff per file", () => {
  assert.equal(typeof review.renderExternalHandoffReviewHtml, "function");
  const html = review.renderExternalHandoffReviewHtml(payload, { requestId: "request-1", disabled: false });
  assert.match(html, /演化交接标题/);
  assert.match(html, /已通过隔离语法检查；未运行功能测试/);
  assert.match(html, /展开完整差异/);
  assert.match(html, /同意合入/);
  assert.doesNotMatch(html, /<img src=x onerror/);
  assert.match(html, /本地稳定版（不推送）/);
  assert.match(html, /新增 1 · 更新 1/);
  assert.match(html, /已通过隔离语法检查；未运行功能测试/);
  assert.match(html, /src\/new\.ts/);
  assert.match(html, /--- \/dev\/null/);
  assert.match(html, /data-external-handoff-defer="request-1"/);
  assert.doesNotMatch(html, /<script>alert/);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(html, /data-external-handoff-file-diff/);
});

test("malformed marked handoff never renders an approval action", () => {
  assert.equal(typeof review.renderMalformedExternalHandoffReviewHtml, "function");
  const html = review.renderMalformedExternalHandoffReviewHtml("bad <payload>", "request-2");
  assert.match(html, /无法安全核对/);
  assert.match(html, /data-confirm="n"/);
  assert.doesNotMatch(html, /data-confirm="y"/);
  assert.match(html, /&lt;payload&gt;/);
});


test("pending review affordance offers scoped continue and explicit close", () => {
  assert.equal(typeof review.renderExternalHandoffPendingHtml, "function");
  const html = review.renderExternalHandoffPendingHtml([{ commit: payload.commit, title: "待审 <标题>" }]);
  assert.match(html, /data-external-handoff-resume=/);
  assert.match(html, /继续审核/);
  assert.match(html, /data-external-handoff-dismiss=/);
  assert.doesNotMatch(html, /<标题>/);
  const shell = readFileSync(new URL("../src/shells/unified/index.ts", import.meta.url), "utf8");
  assert.match(shell, /external_handoff\.review\.list/);
  assert.match(shell, /external_handoff\.review\.\$\{action\}/);
  assert.match(shell, /external_handoff\.review\.defer/);
  assert.match(shell, /external_handoff\.review\.pending/);
  assert.match(shell, /external_handoff\.review\.result/);
  assert.match(shell, /data-pending-confirm-hint/);
});


test("only the backend-confirmed kind selects external review routing", () => {
  assert.equal(typeof review.requiresExternalHandoffReview, "function");
  assert.equal(review.requiresExternalHandoffReview(encoded(), undefined), false);
  assert.equal(review.requiresExternalHandoffReview(encoded(), "ordinary_tool"), false);
  assert.equal(review.requiresExternalHandoffReview(encoded(), "external_handoff_review"), true);
  assert.equal(review.requiresExternalHandoffReview("ordinary prompt", "external_handoff_review"), true);
});
