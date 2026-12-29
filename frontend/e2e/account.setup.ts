import { test } from "@playwright/test";
import { login } from "./login";
test("compte de test", ({ page }) => login(page));
