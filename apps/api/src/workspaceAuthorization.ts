import type { IncomingHttpHeaders } from "node:http";
import {
  requireBrowserMutationCsrf,
  requireNoBrowserAuthorization,
  requireTopomareIdentityMatch,
  TopomareBrowserError,
  type TopomareBrowserRequestContext,
  type TopomareBrowserSession,
  type TopomareBrowserUpstream
} from "./topomareBrowser.js";

export type WorkspacePermission = "review" | "operate" | "submit" | "configure" | "read";

export interface WorkspaceActor {
  topomareUserId: string;
  displayName: string;
}

export interface WorkspaceAuthorization {
  actor: WorkspaceActor;
  context: TopomareBrowserRequestContext;
  permission: WorkspacePermission;
  session: TopomareBrowserSession;
}

export type WorkspacePlatformAuthorization = Pick<
  TopomareBrowserUpstream,
  | "context"
  | "requireSession"
  | "requireReviewAuthorization"
  | "requireOperationAuthorization"
  | "requireSubmissionAuthorization"
  | "requireConfigurationAuthorization"
>;

function assertProjectionIdentity(session: TopomareBrowserSession, topomareUserId: string): void {
  requireTopomareIdentityMatch(session, { topomareUserId });
}

export async function authorizeWorkspaceRequest(
  platform: WorkspacePlatformAuthorization,
  headers: IncomingHttpHeaders,
  input: { permission: WorkspacePermission; mutation: boolean }
): Promise<WorkspaceAuthorization> {
  const context = platform.context(headers);
  if (input.mutation) {
    requireBrowserMutationCsrf(context);
  } else {
    requireNoBrowserAuthorization(context);
  }

  // Both projections are fetched for every request. In particular, a browser
  // mutation never relies on a capability cached by the UI or a prior API
  // request, so revoked sessions/grants fail closed.
  const session = await platform.requireSession(context);
  if (input.permission === 'read') {
    for (const grant of ['requireReviewAuthorization','requireOperationAuthorization','requireSubmissionAuthorization','requireConfigurationAuthorization'] as const) {
      try {
        const projection = await platform[grant](context);
        assertProjectionIdentity(session,projection.topomareUserId);
        return {actor:{topomareUserId:session.user.id,displayName:session.user.displayName},context,permission:input.permission,session};
      } catch(error) { if (!(error instanceof TopomareBrowserError) || error.statusCode !== 403) throw error; }
    }
    throw new TopomareBrowserError('central_rejected','No Rockingest workspace grant',403);
  }
  const projection = input.permission === "review"
    ? await platform.requireReviewAuthorization(context)
    : input.permission === "operate"
    ? await platform.requireOperationAuthorization(context)
    : input.permission === "submit"
    ? await platform.requireSubmissionAuthorization(context)
    : await platform.requireConfigurationAuthorization(context);

  assertProjectionIdentity(session, projection.topomareUserId);
  return {
    actor: {
      topomareUserId: session.user.id,
      displayName: session.user.displayName
    },
    context,
    permission: input.permission,
    session
  };
}

export const workspaceAuthorizationInternals = { assertProjectionIdentity };
