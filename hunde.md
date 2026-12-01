# RELAYAI — PUBLIC WEBSITE UI/UX IMPLEMENTATION

## 1. Your Mission

Design and implement a complete, professional public-facing website for RelayAI.

RelayAI is an API-first AI support infrastructure platform. Customer companies integrate RelayAI into their own applications and backends through APIs.

The website must communicate that RelayAI is a serious developer-focused API product.

Your job is to create an excellent public website experience that makes developers understand the product, explore its capabilities, read the documentation, understand the pricing, and confidently create an account.

IMPORTANT SCOPE RESTRICTION:

This task focuses exclusively on the public-facing UI/UX.

Implement these public surfaces:

- Landing page.
- Product information.
- Pricing page.
- Public documentation.
- Quickstart page.
- Signup page.
- Login page.
- Forgot-password page.
- Public navigation and footer.

Do not redesign the authenticated developer dashboard.
Do not redesign the platform-admin dashboard.
Do not implement Phase 2 API management features.
Do not rebuild the backend or authentication architecture.
Do not modify existing business logic unnecessarily.

Inspect the existing frontend and integrate the public website into the existing project.

Preserve the existing technology stack and conventions.

---

# 2. Design Inspiration

Use these real developer platforms as design references.

Primary inspiration:

1. Resend — https://resend.com
2. Stripe — https://stripe.com
3. Clerk — https://clerk.com
4. Supabase — https://supabase.com
5. Vercel — https://vercel.com

Study their public websites and take inspiration from:

- Navigation structure.
- Hero compositions.
- Typography.
- Product explanations.
- API code demonstrations.
- Developer-focused messaging.
- Documentation layouts.
- Pricing presentation.
- Authentication interfaces.
- Responsive behavior.
- Interaction details.

Do not copy their websites directly.

Create an original RelayAI visual identity.

Design direction:

- Resend's developer-first presentation.
- Stripe's professionalism.
- Vercel's clean typography and spacing.
- Clerk's simple authentication experience.
- Supabase's approachable technical explanations.

The final result should look like a real developer infrastructure company, not a generic AI-generated SaaS template.

---

# 3. Visual Identity and Design System

The website should feel:

- Natural.
- Minimal.
- Professional.
- Modern.
- Developer-focused.
- Trustworthy.
- Premium without excessive decoration.

## Color palette

Use a warm, restrained color palette.

Suggested colors:

- Main background: #F7F6F2
- Primary text: #191919
- Secondary text: #696969
- Card background: #FFFFFF
- Border: #E6E3DD
- Muted terracotta accent: #9C3D32
- Success green: #23865B
- Dark code surfaces: #171717

You may refine the palette to achieve a cohesive design.

Avoid a blue-dominated theme.

Do not use excessive purple gradients, neon colors, glowing effects, or generic AI illustrations.

## Typography

Use Geist or Inter for primary typography.

Use Geist Mono or a similar monospace font for code examples.

Typography should have:

- Strong but readable headings.
- Comfortable body text.
- Clear information hierarchy.
- Appropriate line heights.
- Consistent font weights.

Avoid excessively large headings that consume too much screen space.

## Layout

Use:

- Generous whitespace.
- Consistent spacing.
- Carefully aligned sections.
- Subtle borders.
- Restrained shadows.
- Professional card layouts.
- Consistent button sizes.
- Clear visual hierarchy.

The website must look excellent on desktop, tablet, and mobile.

---

# 4. Main Navigation

Create a clean and professional navigation bar.

Suggested structure:

RELAYAI

Product
How it works
Documentation
Pricing

Sign in
[Get started]

Requirements:

- RelayAI logo on the left.
- Main navigation links.
- Sign-in link.
- Primary signup CTA.
- Responsive mobile navigation.
- Smooth hover transitions.
- Subtle background transition when scrolling.
- Consistent spacing and alignment.

Keep the navigation relatively compact.

Do not add unnecessary navigation items.

---

# 5. Homepage

Route:

/

The homepage should explain RelayAI clearly and encourage developers to get started.

Implement the following sections in order.

## Section 1 — Hero

Small label:

AI SUPPORT INFRASTRUCTURE

Main headline:

"Intelligent support, built into your product."

Description:

"Connect your application to RelayAI and build intelligent customer support experiences using your company's own knowledge."

Primary CTA:

Get started →

Secondary CTA:

Read the documentation →

The hero should have a balanced two-column layout on desktop.

Left side:
- Small product category label.
- Main headline.
- Concise description.
- Two CTA buttons.

Right side:
- Custom API integration demonstration.

Do not make the hero look like a chatbot interface.

RelayAI is infrastructure for developers, not another chatbot application.

### Hero API demonstration

Create a realistic developer-oriented visual.

Display a code panel:

```python
client = RelayAI(api_key="rl_test_...")

response = client.answers.create(
    question="How can I track my order?"
)

print(response.answer)
```

This is an illustrative code example. Adapt field names and endpoints to the actual supported API.

Show a small response panel beside or below the code.

Example:

REQUEST
POST /v1/...

STATUS
200 OK

RESPONSE
An answer generated using the company's knowledge.

The purpose is to visually explain how an API interaction works.

Use realistic interface details:

- Code syntax highlighting.
- Small status indicators.
- Request and response labels.
- Subtle borders.
- A clean technical layout.

Do not fill the hero with decorative graphics.

---

## Section 2 — Integration Overview

Heading:

"One API. Your application. Smarter support."

Description:

"RelayAI connects your application with intelligent support capabilities powered by your company's knowledge."

Create a clean technical diagram:

YOUR APPLICATION

↓

API REQUEST

↓

RELAYAI API

↓

COMPANY KNOWLEDGE

↓

GROUNDED RESPONSE

↓

YOUR APPLICATION

Use simple boxes, connecting lines, arrows, and small icons.

The diagram should be visually attractive and easy to understand.

Add subtle motion to the connecting indicator.

Avoid complicated architectural diagrams on the public homepage.

---

## Section 3 — Product Capabilities

Heading:

"Everything you need to build intelligent support."

Create four feature cards.

### Card 1: AI Support API

Description:

"Integrate intelligent support capabilities into your existing applications through a straightforward API."

### Card 2: Knowledge Retrieval

Description:

"Ground responses in company-specific information and knowledge."

### Card 3: Document Intelligence

Description:

"Make company documents useful for intelligent information retrieval."

### Card 4: Developer Integration

Description:

"Connect your backend through authenticated APIs and build around your existing architecture."

Each card should have:

- A simple icon.
- Short title.
- Concise description.
- Subtle hover interaction.
- Consistent spacing.

Use Lucide icons or similarly clean icons.

Do not use oversized illustrations.

Only advertise functionality supported by the actual product. Clearly label capabilities that are not yet available.

---

## Section 4 — Developer Experience

Heading:

"Built for developers. Easy to integrate."

Description:

"Start integrating RelayAI into your backend with clear documentation and familiar API workflows."

Create a large code demonstration component.

Language tabs:

- Python
- JavaScript
- cURL

Requirements:

- Realistic code examples.
- Syntax highlighting.
- Copy-code buttons.
- Smooth tab transitions.
- Dark code panel.
- Response example.

Use actual supported API endpoints and request schemas wherever available.

Do not invent working endpoints.

CTA:

Explore API documentation →

---

## Section 5 — How It Works

Heading:

"From integration to intelligent support."

Present three steps.

### 01 — Connect

"Integrate RelayAI into your application's backend using our API."

### 02 — Configure

"Connect your company's knowledge and prepare your support integration."

### 03 — Build

"Use RelayAI's capabilities to deliver intelligent support experiences through your own product."

Use simple visual illustrations or lightweight UI mockups.

Arrange horizontally on desktop and vertically on mobile.

Keep the section easy to understand.

---

## Section 6 — Product Benefits

Explain why developers would choose RelayAI.

Potential messaging:

- Designed for existing applications.
- Company-specific knowledge.
- API-first architecture.
- Secure company-level isolation.
- Developer-friendly integration.

Use short explanations instead of excessive marketing text.

Do not make unsupported performance, security certification, or availability claims.

---

## Section 7 — Pricing

Route:

/pricing

Create a professional pricing section.

Use existing configured plans if they exist.

If no actual pricing has been established, create a clearly identified configurable pricing structure.

Do not invent operational billing integrations, quotas, or prices.

Each pricing card should support:

- Plan name.
- Price or clearly marked placeholder.
- Target customer.
- Included features.
- Usage limits where configured.
- CTA button.

The cards should have subtle visual differences without excessive gradients or decoration.

Ensure pricing is understandable and honest.

---

## Section 8 — FAQ

Heading:

"Frequently asked questions."

Include questions such as:

1. What is RelayAI?
2. How does RelayAI integrate with my application?
3. Do I need my own backend?
4. Can RelayAI use my company's knowledge?
5. Where should I store my API credentials?
6. How does company data isolation work?
7. How do I get started?

Use expandable accordion components.

Add smooth open/close transitions.

Keep the answers concise and technically accurate.

---

## Section 9 — Final CTA

Create a visually strong but minimal closing section.

Headline:

"Build intelligent support into your application."

Description:

"Start building with RelayAI and bring intelligent support capabilities into your product."

Button:

Create your account →

Use a slightly differentiated background or restrained accent treatment.

Do not use a large animated background.

---

# 6. Footer

Create a complete professional footer.

Suggested structure:

RELAYAI

Intelligent support infrastructure for modern applications.

PRODUCT
- Overview
- How it works
- Pricing

DEVELOPERS
- Documentation
- Quickstart
- API Reference

COMPANY
- About
- Contact

LEGAL
- Privacy Policy
- Terms of Service

Include:
- Copyright information.
- Social links only where actual accounts exist.
- Status link only if an actual status page exists.

Ensure all links work.

Do not create dead links.

---

# 7. Public Documentation Experience

Documentation routes:

/docs
/docs/quickstart
/docs/authentication
/docs/api-reference
/docs/errors
/docs/security

Build documentation as a first-class part of the public website.

It should have its own optimized layout while maintaining the RelayAI visual identity.

## Documentation layout

Desktop:

LEFT SIDEBAR:
- Introduction.
- Getting started.
- Quickstart.
- Authentication.
- API Reference.
- Errors.
- Security.

MAIN CONTENT:
- Documentation title.
- Introduction.
- Technical explanations.
- Code examples.
- Request/response examples.

RIGHT SIDEBAR:
- On this page.
- Section links.
- Table of contents.

## Documentation interactions

Implement:

- Search interface.
- Copy-code buttons.
- Syntax highlighting.
- Active sidebar section.
- Expandable navigation.
- Previous/next page navigation.
- Responsive mobile sidebar.
- Readable code blocks.

## Documentation content

Explain:

- What RelayAI does.
- How developers create accounts.
- API authentication.
- How to make an initial API request.
- API request and response structure.
- Error handling.
- API credential security.
- Knowledge integration where supported.

Use the backend's actual OpenAPI schema wherever available.

Do not invent endpoints, request fields, response schemas, or authentication behavior.

If certain API capabilities are not implemented yet, clearly mark them as upcoming or unavailable.

---

# 8. Signup Page

Route:

/signup

Create a clean, professional registration experience.

Visual direction:

- Warm neutral background.
- Centered form or balanced split layout.
- RelayAI logo.
- Clear heading.
- Minimal decoration.
- Comfortable form spacing.

Suggested copy:

"Create your RelayAI account"

"Start building intelligent support into your application."

Fields:

- Full name.
- Work email.
- Password.
- Company name.

Button:

Create account →

Include:

- Input validation.
- Password visibility toggle.
- Password requirements.
- Clear error messages.
- Loading state.
- Link to sign in.
- Privacy and terms links.

Use real authentication integration from the existing project.

Do not create fake registration behavior.

The signup experience should remain simple and avoid asking for unnecessary company information.

---

# 9. Login Page

Route:

/login

Create a matching login interface.

Include:

- Email.
- Password.
- Password visibility toggle.
- Forgot password link.
- Sign-in button.
- Signup link.

Suggested heading:

"Welcome back."

Supporting text:

"Sign in to manage your RelayAI company account."

Include loading, validation, and error states.

Use the existing authentication system.

---

# 10. Password Recovery Pages

Implement matching public UI for:

/forgot-password
/reset-password

Forgot-password page:

- Email input.
- Submit button.
- Confirmation message.
- Link back to login.

Reset-password page:

- New password.
- Confirm password.
- Password requirements.
- Submit button.
- Clear success/error states.

Integrate with the existing backend authentication functionality.

Never expose sensitive recovery tokens unnecessarily.

---

# 11. Animation and Interaction Design

The website should include simple, elegant animations.

The target is:

90% clean static design.
10% purposeful motion.

Animations must enhance the experience without distracting visitors.

## Hero

Create a small API interaction animation:

1. Code request appears.
2. Request indicator moves.
3. Response card appears.
4. Green 200 OK status fades in.
5. Animation resets gently.

Make the loop natural and unhurried.

## Navbar

- Smooth background changes.
- Underline transitions.
- Subtle button hover.
- Mobile menu transitions.

## Feature cards

On hover:

- Move upward approximately 3px.
- Slightly strengthen the border.
- Introduce a small icon transition.

## Integration diagram

- Slowly animate the connecting indicator.
- Keep the diagram readable.
- Avoid constant movement everywhere.

## Scroll effects

- Gentle fade-in.
- Slight upward movement.
- Small stagger between selected elements.

Do not animate every element.

Do not hide important information until animations complete.

## UI interactions

- Smooth accordion transitions.
- Code-tab transitions.
- Button hover feedback.
- Input focus transitions.
- Loading indicators.
- Subtle page transitions.

## Technical requirements

Use CSS transitions for simple interactions.

Use Framer Motion only where it provides meaningful value.

Respect `prefers-reduced-motion`.

Avoid heavy animation dependencies and performance-intensive effects.

---

# 12. Responsive Design

The complete public experience must work across:

- Desktop.
- Laptop.
- Tablet.
- Mobile.

Pay particular attention to:

- Hero section stacking.
- Mobile navigation.
- Code block horizontal overflow.
- Documentation sidebar.
- Pricing card stacking.
- Form widths.
- Button sizing.
- Footer layout.

Do not simply shrink the desktop design.

Make deliberate mobile layout decisions.

The website should remain easy to navigate and read on smaller screens.

---

# 13. Accessibility and UI Quality

Follow good accessibility practices.

Include:

- Semantic HTML.
- Proper heading hierarchy.
- Keyboard-accessible navigation.
- Visible focus states.
- Appropriate labels.
- Accessible contrast.
- Accessible form errors.
- Appropriate button and link behavior.
- Reduced-motion support.

Avoid:

- Tiny body text.
- Unnecessary animations.
- Poor color contrast.
- Unclear button labels.
- Overcrowded sections.
- Excessive decorative icons.

---

# 14. Implementation Guidelines

Before implementation:

1. Inspect the existing frontend architecture.
2. Understand the routing structure.
3. Identify reusable components.
4. Identify existing styles and design tokens.
5. Inspect available public backend API information.
6. Identify existing signup/login integration.

Then implement the public experience.

Preserve the existing technology stack.

Do not create a disconnected frontend.

Do not replace existing backend functionality.

Do not introduce unnecessary dependencies.

Use reusable components.

Maintain consistent typography, spacing, buttons, forms, cards, and navigation.

Connect signup and login pages to the existing authentication system.

Use the actual API specification for technical documentation.

If an external service is not configured, do not pretend it is operational.

Do not introduce fake pricing or fake product metrics.

---

# 15. Final Quality Checklist

Before completing the work, verify:

PUBLIC WEBSITE
- Homepage is complete.
- Navigation works.
- All homepage sections are present.
- Pricing page works.
- Footer links work.
- Responsive layouts work.

DOCUMENTATION
- Documentation layout works.
- Navigation works.
- Code examples are readable.
- Copy buttons work.
- API documentation reflects actual supported endpoints.

AUTHENTICATION UI
- Signup page works with the existing backend.
- Login page works with the existing backend.
- Forgot-password page is connected.
- Reset-password page is connected.
- Validation and error states work.

DESIGN
- Consistent colors.
- Consistent typography.
- Proper spacing.
- Clean code panels.
- Natural animations.
- No excessive gradients.
- No generic AI illustrations.

QUALITY
- No broken links.
- No dead buttons.
- No horizontal overflow.
- No unnecessary console errors.
- Production frontend build succeeds.
- Existing application functionality remains intact.

---

# 16. Expected Result

The finished RelayAI public website should feel like a combination of the best qualities of Resend, Stripe, and Vercel, while maintaining a distinctive RelayAI identity.

When a developer visits the website, they should immediately understand:

1. What RelayAI is.
2. What problem it solves.
3. How it integrates into their application.
4. What capabilities it offers.
5. Where to find technical documentation.
6. How to create an account.

The overall experience must be natural, technically credible, elegant, responsive, and professional.

Do not prioritize visual complexity over clarity.

Do not build a generic AI landing page.

Build a developer-first public website that could realistically represent an established API infrastructure company.

Complete the implementation, validate it, and provide a summary of the pages and functionality delivered.