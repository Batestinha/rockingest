import { z } from "zod";

export const ActivitySourceSchema = z.enum([
  "rockdev",
  "climbing-ingest",
  "catalog",
  "server",
]);
export const ActivityStateSchema = z.enum([
  "running",
  "waiting",
  "retrying",
  "blocked",
  "paused",
  "succeeded",
  "failed",
  "interrupted",
  "superseded",
  "cancelled",
  "progressed",
  "deferred",
  "skipped",
  "expired",
  "rolled_back",
  "unknown",
]);
const Time = z.string().datetime({ offset: true });
export const ActivityTaskSchema = z
  .object({
    id: z
      .string()
      .min(3)
      .max(200)
      .regex(/^[a-zA-Z0-9:._-]+$/u),
    source: ActivitySourceSchema,
    activity: z.string().min(1).max(80),
    executor: z
      .string()
      .regex(/^[a-z][a-z0-9-]{2,79}$/u)
      .optional(),
    title: z.string().min(1).max(240),
    kind: z.enum(["member", "automatic"]),
    state: ActivityStateSchema,
    createdAt: Time,
    updatedAt: Time,
    startedAt: Time.nullable(),
    completedAt: Time.nullable(),
    heartbeatAt: Time.nullable(),
    stage: z.string().max(100).nullable(),
    progress: z
      .object({
        completed: z.number().nonnegative(),
        total: z.number().positive(),
        unit: z.enum(["steps", "files", "pages", "bytes"]),
      })
      .strict()
      .refine((v) => v.completed <= v.total)
      .nullable(),
    reason: z
      .string()
      .regex(/^[a-z][a-z0-9_]{0,127}$/u)
      .nullable(),
    retryAt: Time.nullable(),
    attempts: z.number().int().nonnegative(),
    // Relative application navigation only. Credentials and document contents are never telemetry.
    path: z
      .string()
      .max(512)
      .regex(/^\/(?!\/)[^\s\\]*$/u)
      .nullable(),
  })
  .strict();
export type ActivityTask = z.infer<typeof ActivityTaskSchema>;
export type ActivitySource = z.infer<typeof ActivitySourceSchema>;
export const ActivityQuerySchema = z
  .object({
    view: z
      .enum(["active", "attention", "running", "waiting", "history", "all"])
      .default("active"),
    source: ActivitySourceSchema.optional(),
    kind: z.enum(["member", "automatic"]).optional(),
    q: z.string().trim().max(120).default(""),
    after: z.string().max(300).default(""),
    since: Time.optional(),
    limit: z.coerce.number().int().min(1).max(100).default(50),
    id: z.string().max(200).optional(),
    admissionBlocks: z
      .array(
        z
          .object({
            source: ActivitySourceSchema,
            activity: z.string().max(80),
            code: z.string().regex(/^[a-z][a-z0-9_]{0,127}$/u),
            retryAt: Time.nullable().default(null),
            executor: z
              .string()
              .regex(/^[a-z][a-z0-9-]{2,79}$/u)
              .optional(),
          })
          .strict(),
      )
      .max(96)
      .default([]),
  })
  .strict();
export type ActivityQuery = z.infer<typeof ActivityQuerySchema>;
export const ActivityCountsSchema = z
  .object({
    running: z.number().int().nonnegative(),
    waiting: z.number().int().nonnegative(),
    attention: z.number().int().nonnegative(),
    total: z.number().int().nonnegative(),
  })
  .strict();
export const ActivityProviderPageSchema = z
  .object({
    schemaVersion: z.literal("topomare.activity-provider.v1"),
    source: ActivitySourceSchema,
    observedAt: Time,
    tasks: z.array(ActivityTaskSchema).max(101),
    counts: ActivityCountsSchema,
    hasMore: z.boolean(),
  })
  .strict();
export type ActivityProviderPage = z.infer<typeof ActivityProviderPageSchema>;
export const ActivityPageSchema = z
  .object({
    observedAt: Time,
    sources: z
      .array(
        z
          .object({
            source: ActivitySourceSchema,
            availability: z.enum(["current", "unavailable"]),
            observedAt: Time.nullable(),
          })
          .strict(),
      )
      .length(4),
    tasks: z.array(ActivityTaskSchema).max(100),
    counts: ActivityCountsSchema,
    nextCursor: z.string().max(300).nullable(),
  })
  .strict();
export type ActivityPage = z.infer<typeof ActivityPageSchema>;
export const ACTIVITY_TERMINAL = new Set([
  "succeeded",
  "failed",
  "interrupted",
  "superseded",
  "cancelled",
  "progressed",
  "deferred",
  "skipped",
  "expired",
  "rolled_back",
]);
export function activityKey(
  task: ActivityTask,
  view: ActivityQuery["view"],
): string {
  const terminal = ACTIVITY_TERMINAL.has(task.state);
  const rank =
    view === "history"
      ? 0
      : ["blocked", "failed", "interrupted"].includes(task.state)
        ? 0
        : task.state === "running"
          ? 1
          : terminal
            ? 3
            : 2;
  const time =
    view === "history"
      ? 9_999_999_999_999 - Date.parse(task.completedAt ?? task.updatedAt)
      : Date.parse(task.createdAt);
  return `${rank}:${String(time).padStart(13, "0")}:${task.id}`;
}
export function activityMatches(
  task: ActivityTask,
  query: ActivityQuery,
): boolean {
  if (
    (query.id && query.id !== task.id) ||
    (query.source && query.source !== task.source) ||
    (query.kind && query.kind !== task.kind)
  )
    return false;
  if (
    query.q &&
    !`${task.title} ${task.id} ${task.activity}`
      .toLowerCase()
      .includes(query.q.toLowerCase())
  )
    return false;
  if (
    ACTIVITY_TERMINAL.has(task.state) &&
    Date.parse(task.completedAt ?? task.updatedAt) <
      Date.parse(
        query.since ?? new Date(Date.now() - 86_400_000).toISOString(),
      ) &&
    !query.id
  )
    return false;
  return (
    query.id !== undefined ||
    query.view === "all" ||
    (query.view === "active"
      ? !ACTIVITY_TERMINAL.has(task.state)
      : query.view === "history"
        ? ACTIVITY_TERMINAL.has(task.state)
        : query.view === "attention"
          ? ["blocked", "failed", "interrupted"].includes(task.state)
          : query.view === "waiting"
            ? ["waiting", "retrying", "paused"].includes(task.state)
            : task.state === "running")
  );
}
export function activityPage(
  source: ActivitySource,
  tasks: ActivityTask[],
  query: ActivityQuery,
  observedAt = new Date().toISOString(),
): ActivityProviderPage {
  const hardBlocks = new Set([
    "runtime_configuration_unavailable",
    "runtime_image_unavailable",
    "agent_auth_unavailable",
    "agent_assignment_unavailable",
    "fixture_evidence_missing",
  ]);
  const decorated = tasks.map((task) => {
    const block = query.admissionBlocks.find(
      (b) =>
        b.source === task.source &&
        (b.executor
          ? b.executor === task.executor
          : b.activity === task.activity),
    );
    if (!block || !["waiting", "retrying"].includes(task.state)) return task;
    const state: ActivityTask["state"] = hardBlocks.has(block.code)
      ? "blocked"
      : block.code === "admission_paused"
        ? "paused"
        : block.code === "retry_backoff"
          ? "retrying"
          : task.state;
    return {
      ...task,
      state,
      reason: block.code,
      retryAt: task.retryAt ?? block.retryAt,
    };
  });
  const scoped = decorated.filter((t) =>
    activityMatches(t, { ...query, view: "all" }),
  );
  const matching = scoped
    .filter((t) => activityMatches(t, query))
    .sort((a, b) =>
      activityKey(a, query.view) < activityKey(b, query.view) ? -1 : 1,
    );
  const page = matching.filter((t) => activityKey(t, query.view) > query.after);
  return {
    schemaVersion: "topomare.activity-provider.v1",
    source,
    observedAt,
    tasks: page.slice(0, query.limit),
    hasMore: page.length > query.limit,
    counts: {
      total: scoped.length,
      running: scoped.filter((t) => t.state === "running").length,
      waiting: scoped.filter((t) =>
        ["waiting", "retrying", "paused"].includes(t.state),
      ).length,
      attention: scoped.filter((t) =>
        ["blocked", "failed", "interrupted"].includes(t.state),
      ).length,
    },
  };
}
