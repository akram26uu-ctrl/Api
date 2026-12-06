import { AccountSettingsUpdate, AuthSession, ChangePasswordPayload, InvitationPreview, LoginCredentials, RegisterPayload, TeamInvitation, TeamMember, TeamOverview } from './types';
export interface GoogleProfile { email: string; first_name: string; last_name: string; }
export type GoogleCallbackResult = { status: 'signed_in'; session: AuthSession } | { status: 'signup_required'; profile: GoogleProfile };
export interface SessionInfo { id:string; created_at:string; last_seen_at:string; expires_at:string; current:boolean; }
import { ControlPlaneError, CONTROL_PLANE_CONFIG, controlPlaneFetch } from './controlPlane';
import { OrdiumApiError } from './client';

export interface AuthCapabilityStatus {
  hasAccountEndpoints: boolean;
  apiKeyAuthActive: boolean;
  registrationStatus: 'invite_only' | 'closed_preview' | 'open' | 'api_key_only';
  message: string;
}

function fromControlPlaneError(error: unknown): OrdiumApiError {
  if (error instanceof ControlPlaneError) {
    return new OrdiumApiError(error.statusCode, error.code, error.message, error.requestId);
  }
  return OrdiumApiError.fromStatus(500, 'Unable to reach the ORDIUM account service.');
}

export const authApi = {
  getCapabilities(): AuthCapabilityStatus {
    const configured = Boolean(CONTROL_PLANE_CONFIG.baseUrl);
    return {
      hasAccountEndpoints: configured,
      apiKeyAuthActive: true,
      registrationStatus: configured ? 'open' : 'closed_preview',
      message: configured
        ? 'Connected to the ORDIUM account service.'
        : 'Account service is not configured.',
    };
  },

  async login(credentials: LoginCredentials): Promise<AuthSession> {
    try {
      const session = await controlPlaneFetch<AuthSession>('/api/v1/auth/login', {
        method: 'POST',
        body: JSON.stringify(credentials),
      });
      return session;
    } catch (error) {
      throw fromControlPlaneError(error);
    }
  },

  async register(payload: RegisterPayload): Promise<AuthSession> {
    if (!payload.organization?.trim()) {
      throw OrdiumApiError.fromStatus(422, 'Store or company name is required.', 'organization');
    }
    try {
      const session = await controlPlaneFetch<AuthSession>('/api/v1/auth/register', {
        method: 'POST',
        body: JSON.stringify({
          email: payload.email,
          password: payload.password,
          first_name: payload.first_name ?? '',
          last_name: payload.last_name ?? '',
          organization_name: payload.organization,
          country: payload.country ?? 'Algeria',
          wilaya: payload.wilaya ?? null,
          city: payload.city ?? null,
          website_url: payload.website_url ?? null,
          ecommerce_platform: payload.ecommerce_platform ?? null,
          business_type: payload.business_type ?? null,
          primary_market: payload.primary_market ?? null,
          phone: payload.phone ?? null,
          monthly_orders: payload.monthly_orders ?? null,
        }),
      });
      return session;
    } catch (error) {
      throw fromControlPlaneError(error);
    }
  },

  async resendVerification(email: string): Promise<{ message: string }> {
    try {
      return await controlPlaneFetch<{ message: string }>('/api/v1/auth/resend-verification', {
        method: 'POST',
        body: JSON.stringify({ email }),
      });
    } catch (error) {
      throw fromControlPlaneError(error);
    }
  },

  async forgotPassword(email: string): Promise<{ message: string }> {
    try {
      return await controlPlaneFetch<{ message: string }>('/api/v1/auth/forgot-password', { method: 'POST', body: JSON.stringify({ email }) });
    } catch (error) {
      throw fromControlPlaneError(error);
    }
  },

  async resetPassword(token: string, newPassword: string): Promise<void> {
    try {
      await controlPlaneFetch<void>('/api/v1/auth/reset-password', { method: 'POST', body: JSON.stringify({ token, new_password: newPassword }) });
    } catch (error) {
      throw fromControlPlaneError(error);
    }
  },

  async verifyEmail(token: string): Promise<AuthSession> {
    try {
      const session = await controlPlaneFetch<AuthSession>('/api/v1/auth/verify-email', { method: 'POST', body: JSON.stringify({ token }) });
      return session;
    } catch (error) {
      throw fromControlPlaneError(error);
    }
  },

  async updateAccount(payload: AccountSettingsUpdate): Promise<AuthSession> {
    try {
      return await controlPlaneFetch<AuthSession>('/api/v1/auth/account', {
        method: 'PATCH',
        body: JSON.stringify(payload),
      });
    } catch (error) {
      throw fromControlPlaneError(error);
    }
  },

  async changePassword(payload: ChangePasswordPayload): Promise<void> {
    try {
      await controlPlaneFetch<void>('/api/v1/auth/change-password', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
    } catch (error) {
      throw fromControlPlaneError(error);
    }
  },

  async exportAccount(): Promise<void> { const response = await fetch(`${CONTROL_PLANE_CONFIG.baseUrl}/api/v1/auth/export`, { credentials:'include' }); if (!response.ok) throw OrdiumApiError.fromStatus(response.status, 'Unable to export account data.'); const blob = await response.blob(); const url = URL.createObjectURL(blob); const link = document.createElement('a'); link.href=url; link.download='ordium-account-export.json'; link.click(); URL.revokeObjectURL(url); },
  async listSessions(): Promise<SessionInfo[]> { try { return await controlPlaneFetch<SessionInfo[]>('/api/v1/auth/sessions', { method: 'GET' }); } catch (error) { throw fromControlPlaneError(error); } },
  async revokeSession(id: string): Promise<void> { try { await controlPlaneFetch<void>(`/api/v1/auth/sessions/${encodeURIComponent(id)}/revoke`, { method: 'POST', body: '{}' }); } catch (error) { throw fromControlPlaneError(error); } },
  async revokeOtherSessions(): Promise<void> { try { await controlPlaneFetch<void>('/api/v1/auth/sessions/revoke-others', { method: 'POST', body: '{}' }); } catch (error) { throw fromControlPlaneError(error); } },

  // ---- team ----
  async getTeam(): Promise<TeamOverview> {
    try { return await controlPlaneFetch<TeamOverview>('/api/v1/auth/team', { method: 'GET' }); } catch (error) { throw fromControlPlaneError(error); }
  },
  async inviteMember(body: { email: string; role: string; permissions?: string[] }): Promise<TeamInvitation> {
    try { return await controlPlaneFetch<TeamInvitation>('/api/v1/auth/team/invitations', { method: 'POST', body: JSON.stringify(body) }); } catch (error) { throw fromControlPlaneError(error); }
  },
  async resendInvitation(id: string): Promise<TeamInvitation> {
    try { return await controlPlaneFetch<TeamInvitation>(`/api/v1/auth/team/invitations/${encodeURIComponent(id)}/resend`, { method: 'POST', body: '{}' }); } catch (error) { throw fromControlPlaneError(error); }
  },
  async revokeInvitation(id: string): Promise<void> {
    try { await controlPlaneFetch<void>(`/api/v1/auth/team/invitations/${encodeURIComponent(id)}`, { method: 'DELETE' }); } catch (error) { throw fromControlPlaneError(error); }
  },
  async updateMember(id: string, body: { role: string; permissions?: string[] }): Promise<TeamMember> {
    try { return await controlPlaneFetch<TeamMember>(`/api/v1/auth/team/members/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(body) }); } catch (error) { throw fromControlPlaneError(error); }
  },
  async removeMember(id: string): Promise<void> {
    try { await controlPlaneFetch<void>(`/api/v1/auth/team/members/${encodeURIComponent(id)}`, { method: 'DELETE' }); } catch (error) { throw fromControlPlaneError(error); }
  },
  async lookupInvitation(token: string): Promise<InvitationPreview> {
    try { return await controlPlaneFetch<InvitationPreview>('/api/v1/auth/team/invitations/lookup', { method: 'POST', body: JSON.stringify({ token }) }); } catch (error) { throw fromControlPlaneError(error); }
  },
  async acceptInvitation(body: { token: string; first_name: string; last_name: string; password: string }): Promise<AuthSession> {
    try { return await controlPlaneFetch<AuthSession>('/api/v1/auth/team/invitations/accept', { method: 'POST', body: JSON.stringify(body) }); } catch (error) { throw fromControlPlaneError(error); }
  },

  // ---- sign in with Google (OIDC + PKCE; the server keeps the verifier) ----
  async providers(): Promise<{ google: boolean }> {
    try { return await controlPlaneFetch<{ google: boolean }>('/api/v1/auth/providers', { method: 'GET' }); } catch { return { google: false }; }
  },
  async googleStart(): Promise<string> {
    try { return (await controlPlaneFetch<{ authorization_url: string }>('/api/v1/auth/google/start', { method: 'POST', body: '{}' })).authorization_url; } catch (error) { throw fromControlPlaneError(error); }
  },
  async googleCallback(code: string, state: string): Promise<GoogleCallbackResult> {
    try { return await controlPlaneFetch<GoogleCallbackResult>('/api/v1/auth/google/callback', { method: 'POST', body: JSON.stringify({ code, state }) }); } catch (error) { throw fromControlPlaneError(error); }
  },
  async googlePending(): Promise<GoogleProfile> {
    try { return await controlPlaneFetch<GoogleProfile>('/api/v1/auth/google/pending', { method: 'GET' }); } catch (error) { throw fromControlPlaneError(error); }
  },
  async googleComplete(payload: Omit<RegisterPayload, 'email' | 'password'>): Promise<AuthSession> {
    try {
      return await controlPlaneFetch<AuthSession>('/api/v1/auth/google/complete', {
        method: 'POST',
        body: JSON.stringify({
          first_name: payload.first_name ?? '',
          last_name: payload.last_name ?? '',
          organization_name: payload.organization ?? '',
          country: payload.country ?? 'Algeria',
          wilaya: payload.wilaya ?? null,
          city: payload.city ?? null,
          website_url: payload.website_url ?? null,
          ecommerce_platform: payload.ecommerce_platform ?? null,
          business_type: payload.business_type ?? null,
          primary_market: payload.primary_market ?? null,
          phone: payload.phone ?? null,
          monthly_orders: payload.monthly_orders ?? null,
        }),
      });
    } catch (error) { throw fromControlPlaneError(error); }
  },

  async me(): Promise<AuthSession> {
    try {
      return await controlPlaneFetch<AuthSession>('/api/v1/auth/me', { method: 'GET' });
    } catch (error) {
      throw fromControlPlaneError(error);
    }
  },

  async logout(): Promise<void> {
    try {
      await controlPlaneFetch<void>('/api/v1/auth/logout', { method: 'POST', body: '{}' });
    } catch {
      // Best-effort logout; browser cookie is server-managed.
    } finally {
    }
  },
};
