import { expect, test } from "@playwright/test";

test("settings issues a connection link that redeems once", async ({ page, request }) => {
  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
  const linkCard = page.locator("section", { has: page.getByRole("heading", { name: "One-time connection link" }) });
  await linkCard.getByRole("button", { name: "Create link" }).click();
  const url = await linkCard.getByTestId("secret").textContent();
  expect(url).toMatch(/\/onboard\/[A-Za-z0-9_-]{20,}$/);

  const path = new URL(url!).pathname;
  const api = process.env.ALBERT_API_URL!;
  const manifest = await (await request.get(`${api}${path}/manifest`)).json();
  expect(manifest.capabilities).toEqual(["console.read"]);
  const redeemed = await request.post(manifest.redeem_url.replace(/^https?:\/\/[^/]+/, api), {
    data: { agent_name: "e2e", capabilities: ["console.read"] },
  });
  expect(redeemed.status()).toBe(201);
  const replay = await request.post(`${api}${path}/redeem`, { data: { agent_name: "again" } });
  expect(replay.status()).toBe(410);

  await page.reload();
  await expect(page.getByTestId("links").getByText("used", { exact: true })).toBeVisible();
});

test("settings issues and revokes a least-privilege key", async ({ page }) => {
  await page.goto("/settings");
  const keyCard = page.locator("section", { has: page.getByRole("heading", { name: "Least-privilege API key" }) });
  await keyCard.getByLabel("Name").fill("e2e reader");
  await keyCard.getByRole("button", { name: "Create key" }).click();
  await expect(keyCard.getByTestId("secret")).toHaveText(/^alb_/);

  const row = page.getByTestId("keys").getByRole("row", { name: /e2e reader/ });
  await expect(row).toContainText("memory.read");
  page.once("dialog", (dialog) => dialog.accept());
  await row.getByRole("button", { name: "Revoke" }).click();
  await expect(row).toContainText("revoked");
});

test("settings issues a native agent setup link for the standard connect command", async ({ page, request }) => {
  await page.goto("/settings");
  const card = page.locator("section", { has: page.getByRole("heading", { name: "Connect an agent" }) });
  await card.getByLabel("Agent").selectOption("codex");
  await card.getByLabel("Computer").fill("arthur laptop");
  const workspace = card.getByLabel("Workspace", { exact: true });
  if (await workspace.count()) await workspace.selectOption({ label: "Default + shared" });
  await card.getByRole("button", { name: "Create setup link" }).click();

  const url = new URL((await card.getByTestId("secret").textContent())!);
  expect(url.pathname).toMatch(/\/onboard\/[A-Za-z0-9_-]{20,}$/);
  expect([...url.searchParams.keys()]).toEqual(["issuer_key"]);
  await expect(card.getByTestId("setup-steps")).toContainText("albert-codex-lifecycle connect");
  await expect(card.getByTestId("setup-steps")).toContainText("pipx install --force");

  const api = process.env.ALBERT_API_URL!;
  const manifest = await (await request.get(`${api}${url.pathname}/manifest/v2${url.search}`)).json();
  expect(manifest.identity.issuer).toBe("albert-self-hosted");
  expect(manifest.adapter.family).toBe("codex");
  expect(manifest.capabilities).toEqual(["capture.write", "memory.read"]);
  expect(manifest.signature.algorithm).toBe("Ed25519");
  // A native link is never redeemed without the signed v2 flow.
  const v1 = await request.post(`${api}${url.pathname}/redeem`, { data: { agent_name: "x" } });
  expect(v1.status()).toBe(409);

  await page.reload();
  await expect(page.getByTestId("links").getByRole("row", { name: /arthur laptop/ })).toContainText("Codex setup");
});
