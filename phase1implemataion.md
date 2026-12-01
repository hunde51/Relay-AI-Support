# Phase 1 Implementation Plan — Public RelayAI Website

## 1. Objective

Build RelayAI's public-facing website and developer onboarding experience inside the existing frontend. It must explain RelayAI as an API-first AI support infrastructure product, help developers evaluate it, provide accurate public documentation, and let a company owner create or access an account.

This plan follows the public website UI/UX requirements in [`hunde.md`](hunde.md) and the product roles in [`role archecture.md`](role%20archecture.md).

### Phase 1 user outcome

A developer can visit RelayAI, understand what it does and how it integrates, read accurate API documentation, review honest pricing information, create a company account, sign in, and request a password reset. Once authenticated, the user enters the existing authenticated application; Phase 1 does not redesign that application.

## 2. Product and audience assumptions

- RelayAI is an API product. Customer companies integrate its APIs into their own applications and backends.
- A company owner or developer visits the public site and signs in to manage the company's RelayAI account.
- The customer's end users generally remain in the customer's product; they are not users of the RelayAI public site or developer account.
- The RelayAI platform-admin portal is a separate future phase and is out of scope here.
- The existing ticket and customer dashboard is not the public website and is not redesigned by Phase 1.

## 3. Scope

### Included public surfaces

- Public landing page at `/`.
- Product overview and “How it works” sections on the homepage.
- Pricing at `/pricing`.
- Documentation at `/docs` and its pages:
  - `/docs/quickstart`
  - `/docs/authentication`
  - `/docs/api-reference`
  - `/docs/errors`
  - `/docs/security`
- Signup at `/signup`.
- Login at `/login`.
- Password request at `/forgot-password`.
- Password reset at `/reset-password`.
- Shared public navigation, responsive mobile navigation, and footer.
- UI states, responsive behavior, accessibility, and purposeful motion specified in `hunde.md`.
- Minimum backend integration work required to make the public auth forms real and prevent the public UI from relying on unsafe development-only behavior.

### Explicitly excluded

- Redesigning the authenticated company/developer dashboard.
- Building the Phase 2 developer portal features, such as API key management, request analytics, or knowledge-base management UI.
- Building the Phase 3 RelayAI platform-admin portal.
- Replacing the backend architecture, database, or authentication system wholesale.
- Advertising unsupported API capabilities as available.
- Inventing prices, quotas, service levels, certification claims, customer testimonials, social links, or status pages.

## 4. Existing project baseline and integration constraints

### Frontend

- The frontend uses React, TanStack Start, TanStack file-based routing, TypeScript, Tailwind CSS, Radix/shadcn-style components, Lucide icons, and Framer Motion.
- Routes live in `frontend/src/routes`; `routeTree.gen.ts` is generated and must not be edited manually.
- `frontend/src/routes/__root.tsx` currently places every page inside `AppShell`, whose sidebar and topbar are for the authenticated ticket-oriented application. Public pages need a separate layout without that shell.
- Existing design tokens and global styles are in `frontend/src/styles.css`; reuse and extend them instead of creating a disconnected design system.
- Existing auth state is in `frontend/src/lib/auth.tsx`; API requests are assembled in `frontend/src/lib/api/client.ts`.
- Current routes do not include the public website, docs, pricing, login, signup, or password recovery pages.

### Backend

- Company signup exists at `POST /organizations`. Its current fields are `org_name`, `admin_email`, `admin_name`, and `password`; it creates an organization and an `admin` user, then returns a bearer token.
- Login exists at `POST /auth/login` and accepts `email` and `password`.
- The current `/auth/token` endpoint lets a caller provide identity and role fields to mint a token. It is a development shortcut and must not be used by public UI or remain available in a production deployment.
- Password recovery endpoints are not present in the inspected backend. The forgot/reset UI must not pretend to send or reset a password. A minimal, secure backend recovery flow is a Phase 1 dependency.
- Existing external API routes include `POST /v1/tickets` and `GET /v1/tickets/{ticket_id}`, authenticated with `X-API-Key`; these and their actual schemas are the initial API reference baseline.
- Other routes or capabilities must be checked against the actual OpenAPI schema and implementation before being documented as generally available.
- The configured plans and Stripe webhook code do not establish customer-facing prices or a checkout flow. Pricing content therefore needs confirmed plan data or explicitly labeled non-final values.

## 5. User journeys

### Visitor learns about RelayAI

1. Open `/` and understand from the hero that RelayAI is infrastructure developers integrate into their own products.
2. Review the application-to-API-to-company-knowledge diagram and supported capabilities.
3. View code examples, how it works, benefits, FAQ, and final call to action.
4. Continue to docs, pricing, signup, or login.

### Developer evaluates the API

1. Open `/docs` or `/docs/quickstart` from any public page.
2. Find authentication, actual request and response examples, error behavior, and security guidance.
3. Copy a code example and understand that API secrets belong on the developer's backend.
4. Use only API endpoints and schemas supported by the current API contract; mark future capabilities as upcoming or unavailable.

### Company owner signs up

1. Open `/signup` from a clear CTA.
2. Enter name, work email, password, and company name.
3. Receive inline validation and understandable server errors.
4. Submit the form to the real signup endpoint.
5. On success, establish the returned session using the existing auth integration and enter the authenticated application.

### Returning developer signs in or recovers access

1. Sign in at `/login` with email and password.
2. Receive a generic, actionable error for invalid credentials and a loading state while submitting.
3. Use `/forgot-password` to request a reset without revealing whether an email is registered.
4. Use a time-limited, single-use reset token on `/reset-password` to set a new password.

## 6. Information architecture and routes

Use TanStack Start's existing file-based routing. Group public routes under a public layout or equivalent TanStack route-group convention so they do not inherit the authenticated `AppShell`. Keep the current authenticated routes and shell intact. Do not hand-edit `routeTree.gen.ts`.

| Route | Page/layout | Key behavior |
| --- | --- | --- |
| `/` | Public homepage | Hero, integration overview, capabilities, developer experience, how it works, benefits, FAQ, CTA. |
| `/pricing` | Public marketing layout | Honest configured pricing or clearly marked configurable/non-final plan presentation. |
| `/docs` | Documentation layout | Introduction, doc search/navigation, API overview, relevant page links. |
| `/docs/quickstart` | Documentation layout | A real first request with supported API and safe credential handling. |
| `/docs/authentication` | Documentation layout | Actual `X-API-Key` behavior, scopes where applicable, and examples. |
| `/docs/api-reference` | Documentation layout | Actual endpoints, fields, responses, status codes, and schemas. |
| `/docs/errors` | Documentation layout | Error format and codes derived from the API behavior. |
| `/docs/security` | Documentation layout | Credential storage and company-level isolation, with claims limited to implemented controls. |
| `/signup` | Public auth layout | Company name, full name, work email, password, validation, submission, error and success states. |
| `/login` | Public auth layout | Email/password, password visibility, validation, loading, errors, and signup/recovery links. |
| `/forgot-password` | Public auth layout | Request reset and show a non-enumerating confirmation. |
| `/reset-password` | Public auth layout | Validate token, set and confirm password, report expiration/success/errors. |
| Existing authenticated routes | Existing app layout | Preserve current authenticated shell and route behavior; no redesign in this phase. |

### Public navigation

- RelayAI logo links to `/`.
- Compact links: Product (homepage section), How it works, Documentation, Pricing.
- Sign in links to `/login`.
- Primary “Get started” CTA links to `/signup`.
- Mobile menu is keyboard accessible and closes after navigation.
- Navigation background may transition subtly while scrolling; it remains readable and does not obscure content.

### Footer

Use Product, Developers, Company, and Legal groups from `hunde.md`. Every link must resolve to a real page or real external destination. Do not create placeholder social or status links. Company/about/contact and policy destinations must be implemented or have an explicitly agreed destination before being linked.

## 7. Homepage content and behavior

Implement homepage sections in this order, matching `hunde.md`:

1. **Hero:** “AI SUPPORT INFRASTRUCTURE”; “Intelligent support, built into your product.”; concise description; “Get started” and “Read the documentation” CTAs.
2. **Hero API demonstration:** A two-column desktop composition with realistic code and request/response panel. Endpoint and body must either match a supported API or be clearly labeled as illustrative. Do not present the proposed `answers.create` example as a working SDK if that SDK/endpoint does not exist.
3. **Integration overview:** Simple flow from customer application to API request to RelayAI, company knowledge, grounded response, and back to the application.
4. **Product capabilities:** Four cards for AI Support API, Knowledge Retrieval, Document Intelligence, and Developer Integration. Clearly label unavailable capabilities.
5. **Developer experience:** Python, JavaScript, and cURL tabs, copy buttons, syntax highlighting, response example, and documentation CTA. Examples must be consistent with real API schemas.
6. **How it works:** Connect, Configure, Build.
7. **Product benefits:** Existing applications, company-specific knowledge, API-first integration, company isolation, and developer experience; no unsupported performance or compliance claims.
8. **Pricing:** Link to `/pricing`; do not invent prices or working billing behavior.
9. **FAQ:** Answer the seven questions listed in `hunde.md` with accurate, concise product answers.
10. **Final CTA:** Encourage account creation.

The hero must communicate API infrastructure, not depict RelayAI as a standalone chat application. Keep diagrams lightweight and code panels legible.

## 8. Visual system and UI/UX requirements

### Art direction

- Original RelayAI identity, informed by developer-focused clarity and polish from the references in `hunde.md`; do not copy them.
- Natural, minimal, professional, trustworthy, developer-focused, and premium without excess decoration.
- Warm neutral palette: background `#F7F6F2`, text `#191919`, secondary text `#696969`, white cards, border `#E6E3DD`, muted terracotta accent `#9C3D32`, success green `#23865B`, dark code surface `#171717`. Refine only as needed for contrast and consistency.
- Geist or Inter for interface typography; Geist Mono or equivalent for code.
- Generous whitespace, aligned sections, restrained shadows, subtle borders, consistent button sizing, and a clear hierarchy.
- Avoid blue-dominated styling, purple/neon gradients, glowing effects, generic AI imagery, oversized illustrations, and decorative animation backgrounds.

### Documentation experience

- Dedicated docs layout, retaining RelayAI typography and color language.
- Desktop left navigation, readable central content, and right-side table of contents.
- Responsive mobile documentation navigation.
- Search UI with honest behavior. If full-text search is not implemented, provide a useful local page/section index rather than a dead search field.
- Syntax highlighting, copy-code controls, active section state, expandable sidebar groups, previous/next navigation, and readable code blocks.
- All API reference content derived from the generated OpenAPI contract or verified implementation.

### Authentication interfaces

- Warm neutral backgrounds, centered form or restrained split layout, RelayAI logo, minimal decoration, comfortable spacing.
- Signup fields: full name, work email, password, company name.
- Login fields: email and password; forgot-password and signup links.
- Password visibility controls, clear requirements, accessible validation, actionable errors, and submit/loading states.
- Forgot/reset states include pending, generic confirmation, invalid/expired token, validation error, and success.
- Terms and privacy links must point to real documents or approved destinations.

### Motion

- Target roughly 90% static design and 10% purposeful motion.
- Hero sequence: request appears, indicator moves, response appears, `200 OK` fades in, then resets gently.
- Subtle nav, card, accordion, tab, input-focus, loading, and selected scroll transitions.
- Feature card hover lift around 3px with a restrained border/icon response.
- Do not animate every element or delay important content.
- Use CSS transitions for simple motion; use existing Framer Motion only if it materially helps.
- Respect `prefers-reduced-motion` and disable/degrade nonessential loops.

### Responsive behavior

Design intentionally for desktop, laptop, tablet, and mobile. Validate hero stacking, navigation, code overflow, docs navigation, pricing card stacking, forms, buttons, and footer. Use wrapping or controlled horizontal scrolling for code; avoid page-level horizontal overflow.

### Accessibility

- Semantic HTML and a logical heading hierarchy.
- Keyboard-accessible navigation, menus, accordions, tabs, and copy controls.
- Visible focus indicators and accessible color contrast.
- Explicit form labels and error associations; announce async success/errors appropriately.
- Correct link/button semantics and descriptive accessible names.
- Reduced-motion support.

## 9. Authentication and backend integration plan

This section is limited to what the public Phase 1 UI needs; it is not a backend architecture rewrite.

### Signup and login

- Build typed client calls for `POST /organizations` and `POST /auth/login` using the existing backend request/response contracts.
- Map UI fields to backend fields deliberately: `name` to `admin_name`, `work email` to `admin_email`, and company name to `org_name` on signup.
- Handle field validation locally and normalize backend error responses into clear messages.
- On success, use the existing auth provider/session mechanism and redirect to the existing authenticated application entry route.
- Never call `/auth/token` from public pages. Remove or disable that development endpoint in production configuration before launch.
- Do not trust client-stored role or company values as authorization; the server remains authoritative.
- Confirm the token persistence approach before launch. Current code uses `localStorage`; assess XSS exposure and align the UI with the chosen supported session strategy without making the public page depend on a fake session.

### Password recovery gap

The inspected backend has login and signup but no forgot-password or reset-password endpoints. Add a minimal backend capability or explicitly defer those pages; do not show a success message for an email that was not actually processed.

If implemented in Phase 1, the recovery flow must:

- Generate a high-entropy, short-lived, single-use token and store only a hash.
- Send a reset link through a configured email provider.
- Return the same public confirmation for registered and unregistered emails.
- Validate expiry and single use, then update the password hash and invalidate the token.
- Avoid logging or exposing reset tokens.
- Have clear behavior when email delivery is not configured.

### Authentication boundary

- Public pages (home, pricing, docs, signup, login, recovery) remain accessible without a session.
- Existing authenticated pages remain behind the current authenticated application flow.
- Public layout must not accidentally inherit authenticated dashboard navigation or controls.
- No platform-admin UI or privilege is introduced by Phase 1.

## 10. Pricing, product claims, and documentation accuracy

- Inspect configured plans and limits before writing pricing copy.
- If real prices and billing enrollment are not established, use an explicitly identified configurable/non-final presentation and avoid presenting sample prices as actual charges.
- Do not imply checkout, subscription changes, or card management work unless these flows exist.
- Inventory the API using OpenAPI and route/service behavior before writing quickstarts.
- Document the current `X-API-Key` header only if it matches the deployed API behavior.
- Use actual request fields and response examples for existing endpoints, including the current ticket API where appropriate.
- Do not invent a production SDK, `/answers` endpoint, response schema, rate limits, certifications, uptime guarantees, or provider integrations.
- Mark future functionality as “planned” or “not yet available” and keep it separate from the supported API reference.

## 11. Implementation sequence

### Step 1 — Audit and route design

- Inventory existing frontend tokens, reusable components, router conventions, auth request shapes, and OpenAPI routes.
- Identify which existing routes are authenticated and preserve their current behavior.
- Decide a TanStack route-group/layout arrangement that separates public pages from `AppShell`.
- Create a route/content matrix and a verified capability matrix for marketing and docs.

### Step 2 — Public foundation

- Add/extend shared design tokens and typography in the existing style system.
- Build reusable public navigation, mobile navigation, footer, buttons, section containers, cards, form controls, code panels, and alert/loading states.
- Add separate public and documentation layouts without replacing the root document shell or authenticated app shell.

### Step 3 — Homepage and pricing

- Implement homepage sections in the specified order.
- Add code language tabs, copy-to-clipboard feedback, API integration diagram, FAQ accordion, and CTAs.
- Implement pricing from verified plan data or clearly mark it configurable/non-final.
- Ensure every CTA and footer link has a real destination.

### Step 4 — Documentation

- Implement docs navigation/layout and all six listed routes.
- Use actual OpenAPI schemas for API reference and verified examples for quickstart/auth/errors.
- Add navigation, copy code, syntax highlighting, table of contents, active section, mobile menu, and functional search/index behavior.
- Clearly label unsupported/future features.

### Step 5 — Signup, login, and recovery

- Implement public auth pages and accessible client-side validation.
- Connect signup and login to existing backend endpoints.
- Add the minimum real recovery endpoints, mail delivery, token lifecycle, and UI integration; alternatively document recovery as deferred and do not present a nonfunctional form as complete.
- Ensure the dev-token route is unavailable in production and the chosen session behavior is consistent.

### Step 6 — Responsive, accessibility, and final polish

- Review each route at desktop, tablet, and mobile breakpoints.
- Check keyboard-only use, visible focus, contrast, labels, errors, and reduced motion.
- Check code panel overflow, docs navigation, form feedback, and page loading/error states.
- Remove dead links, dead buttons, placeholder metrics, and misleading product claims.

## 12. Component and file organization proposal

Adapt to the repository's established TanStack conventions; generated route files remain generated.

```text
frontend/src/
  routes/
    __root.tsx
    _public/                 # pathless public layout/group if supported by current router setup
      route.tsx
      index.tsx
      pricing.tsx
      signup.tsx
      login.tsx
      forgot-password.tsx
      reset-password.tsx
      docs/
        route.tsx            # docs shell/group
        index.tsx
        quickstart.tsx
        authentication.tsx
        api-reference.tsx
        errors.tsx
        security.tsx
  components/
    public-site/             # nav, mobile nav, footer, homepage sections
    docs/                    # docs sidebar, TOC, search, code block
    auth/                    # fields, password toggle, form feedback
  lib/
    public-content/          # verified feature/pricing/docs content where appropriate
    api/                     # typed signup/login/recovery calls using existing client
```

This is a logical proposal, not a requirement to match these exact filenames. Confirm the installed TanStack Router file conventions before adding route groups. Keep the authenticated dashboard layout separate and do not hand-edit `routeTree.gen.ts`.

## 13. Validation and release checklist

### Functional

- All public routes load directly and navigate correctly.
- Homepage navigation, CTAs, accordions, tabs, and copy controls work.
- Pricing links and all footer destinations resolve.
- Docs navigation/search/index, code copy, previous/next, and mobile sidebar work.
- Signup and login call the real backend and show success, loading, validation, and server-error states.
- Forgot/reset password either complete a real backend flow or are explicitly deferred with no fake success behavior.
- Public routes do not show the authenticated app sidebar; authenticated routes continue using their existing shell.
- No public flow calls the development token endpoint.

### Content and safety

- Every documented route/schema matches OpenAPI or verified backend behavior.
- Unsupported features and non-final plan details are clearly labeled.
- No secret API key is shown as safe for a public client.
- No unsupported uptime, compliance, security certification, or pricing claim is present.

### UI quality

- Desktop, tablet, and mobile layouts are usable and have no page-level horizontal overflow.
- Keyboard navigation and focus order are clear.
- Form controls have labels and accessible errors.
- Reduced-motion preference is respected.
- No dead links/buttons, unconfigured social/status links, or unnecessary console errors remain.

### Project quality

- Preserve the existing frontend stack and avoid unnecessary dependencies.
- Run the production frontend build and the repository's relevant checks after implementation.
- Review the final diff to confirm the authenticated dashboard and unrelated backend business logic were not redesigned or changed unnecessarily.

## 14. Risks and decisions to settle during implementation

1. **API accuracy:** The public examples in `hunde.md` include an illustrative `answers.create` flow. The current API appears to expose ticket endpoints rather than that answer endpoint. Decide whether to present a clearly labeled concept example or use a working endpoint; do not imply unsupported functionality exists.
2. **Password recovery:** No recovery backend was found. Implement the minimal real flow or explicitly defer it; do not simulate success.
3. **Pricing:** Confirm actual prices, entitlements, and billing enrollment before publishing prices or purchase CTAs.
4. **Public legal pages:** Confirm privacy/terms destinations before linking them as published policies.
5. **Session persistence:** Existing auth uses browser local storage. Decide whether Phase 1 retains that mechanism temporarily or includes a minimal safer session adjustment; do not treat a local-storage role value as trusted authority.
6. **Email setup:** Signup currently returns a token directly and does not appear to verify email. Decide whether account verification is required for launch and configure mail only if the flow is actually implemented.

## 15. Out of scope reminder

Phase 1 produces the public marketing, documentation, and account-entry experience. It does not build the API-key/knowledge-base management dashboard from Phase 2 or the RelayAI operator dashboard from Phase 3. It also does not convert the current authenticated ticket-oriented app into a developer portal. Those are separate product phases.
