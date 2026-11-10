import { describe, expect, it, vi } from "vitest";

describe("database pool", () => {
  it("keeps the API running when the database drops an idle connection", async () => {
    vi.stubEnv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none");
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { pool } = await import("./db.js");
    expect(pool.listenerCount("error")).toBeGreaterThan(0);
    const terminated = Object.assign(new Error("terminating connection due to administrator command"), { code: "57P01" });
    expect(() => pool.emit("error", terminated, undefined as never)).not.toThrow();
    expect(String(warn.mock.calls[0]?.[0])).toContain("57P01");
    warn.mockRestore(); vi.unstubAllEnvs(); await pool.end();
  });
});
