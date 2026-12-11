/**
 * First-run Setup checks against a live packaged PALM server.
 *
 * Gated by BASSEPARATE_E2E_PACKAGED=1 so local source-mode `make gate` runs
 * stay unaffected while macOS (and future packaged) CI verifies the real
 * packaged Setup experience in WebKit and Chromium.
 */

import { expect, test } from "@playwright/test";

test.skip(
  process.env.BASSEPARATE_E2E_PACKAGED !== "1",
  "packaged setup spec runs only against a packaged PALM server",
);

test("packaged first-run setup detects bundled tools, gates consent, and skips cleanly", async ({
  page,
  request,
}) => {
  // Ensure each browser project starts on the Setup screen even when sharing
  // one packaged server instance sequentially.
  const reset = await request.post("/api/setup/skip", {
    data: { skip: false },
  });
  expect(reset.ok()).toBe(true);

  const statusResponse = await request.get("/api/setup/status");
  expect(statusResponse.ok()).toBe(true);
  const status = (await statusResponse.json()) as {
    mode: string;
    platform: string;
    environment_variants: string[];
    media_tools_ready: boolean;
    tools: Record<string, { installed?: boolean }>;
  };
  expect(status.mode).toBe("packaged");
  expect(status.media_tools_ready).toBe(true);
  expect(
    Object.values(status.tools).every((tool) => tool.installed === true),
  ).toBe(true);
  if (status.platform === "macos") {
    expect(status.environment_variants).toEqual(["cpu"]);
  }

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/");
  await expect(page.getByTestId("setup-wizard")).toBeVisible();

  // No horizontal overflow at 1280x900.
  const overflow = await page.evaluate(() => ({
    docScrollWidth: document.documentElement.scrollWidth,
    docClientWidth: document.documentElement.clientWidth,
    bodyScrollWidth: document.body.scrollWidth,
    bodyClientWidth: document.body.clientWidth,
  }));
  expect(overflow.docScrollWidth).toBeLessThanOrEqual(overflow.docClientWidth);
  expect(overflow.bodyScrollWidth).toBeLessThanOrEqual(
    overflow.bodyClientWidth,
  );

  // Bundled media and analysis tools are installed with no download buttons.
  const mediaSection = page.getByTestId("setup-media-tools");
  await expect(mediaSection).toContainText("Installed");
  await expect(page.getByTestId("setup-media-install")).toHaveCount(0);

  const toolsSection = page.getByTestId("setup-tools");
  await expect(toolsSection).toContainText("Installed");
  await expect(page.getByTestId("setup-tools-install")).toHaveCount(0);

  // CPU option is present (and preselected on single-variant macOS); CUDA option is hidden on macOS.
  const cpuRadio = page.getByRole("radio", { name: "CPU environment" });
  await expect(cpuRadio).toBeVisible();
  if (status.platform === "macos") {
    await expect(cpuRadio).toBeChecked();
    await expect(
      page.getByRole("radio", { name: "CUDA environment" }),
    ).toHaveCount(0);
    await expect(page.getByTestId("setup-environments")).not.toContainText(
      "NVIDIA",
    );
  }

  // Install recommended setup stays disabled until required licences are accepted.
  const recommendedButton = page.getByTestId("setup-recommended-install");
  await expect(recommendedButton).toBeDisabled();

  await cpuRadio.check();
  await page.getByLabel("Accept CPU environment licence").check();
  await page.getByLabel("Accept Demucs htdemucs_ft licence").check();
  await expect(recommendedButton).toBeEnabled();

  // Skipping setup transitions cleanly into the studio shell.
  await page.getByTestId("setup-skip").click();
  await expect(page.getByTestId("transport-toggle")).toBeVisible();
  await expect(page.getByTestId("studio-rail")).toBeVisible();
});
