# Team members and permissions — design

## Intent
A store owner invites order-confirmation staff and other teammates by email. Each
person signs in with their own account and sees and does only what their
permissions allow. (The user asked for this on 2026-11-20 and left the details
to Claude, on one condition: no existing feature may be removed.)

## Model (control plane)
- `memberships.role`: `owner` | `admin` | `confirmation` | `shipping` | `viewer` |
  `custom`. The role is a label and a preset.
- `memberships.permissions`: the list of permissions that is actually enforced.
  The owner always has every permission and cannot be edited or removed.
- `team_invitations` table: organisation, email, role, permissions, inviter,
  `token_hash` (SHA-256), `expires_at` (7 days), `accepted_at`, `revoked_at`.
- One account belongs to one organisation, as today. Only an email with no
  Ordium account can be invited.

## Permissions
| Code | Allows |
|---|---|
| orders.view | orders, order details, confirmation metrics, read-only shipments and stock |
| orders.confirm | record confirmation attempts and outcomes |
| orders.export | CSV export (customer personal data) |
| analytics.view | overview, analytics, metrics, identity network |
| shipping.manage | decision queue, shipments, and their actions |
| inventory.manage | products and stock |
| settings.manage | stores, connections, risk rules, confirmation settings, carriers, phone lists, organisation details |
| developers.manage | API keys, webhooks, audit log, simulator |
| billing.manage | plans and payment |
| team.manage | invite, edit and remove members (never above the manager's own permissions) |

Presets:
- admin: everything except billing.
- confirmation: orders.view and orders.confirm.
- shipping: orders.view, shipping.manage and inventory.manage.
- viewer: orders.view and analytics.view.

## Enforcement
The dashboard keys give full access to the merchant, so every dashboard
request is checked in the control-plane proxy. Each (path, method) maps to the
permissions that allow it.
- An allowlisted path with no mapping defaults to owner only.
- A denial returns `403 permission_denied:<code>`.
- Control-plane endpoints:
  - Editing organisation details needs settings.manage. Any member can change
    their own name.
  - Team endpoints need team.manage.
- Permission changes apply on the member's next request.
- Removing a member revokes their sessions and dashboard keys and deletes the
  account, so the email can be invited again.

## Flow
1. The owner or a manager invites. An email goes out (Arabic and English) with
   `PUBLIC_BASE_URL/accept-invite?token=…`. The link is also shown to the
   inviter so it can be copied.
2. The invitee opens the link and sees the organisation, inviter and role, then
   enters their name and a password.
3. The account is created as active and verified (holding the token proves the
   email), and they are signed in.
4. Invitations can be resent, which issues a new token and voids the old one,
   or revoked.

## Dashboard
- New "Team" section in Settings: members, pending invitations, invite form
  with role presets and permission checkboxes, editing, removal.
- Tabs and settings sections the member cannot use are hidden. The default tab
  is the first one allowed (for example Orders for confirmation staff).
- The billing panel is shown only with billing.manage.
- The public `/accept-invite` page.
