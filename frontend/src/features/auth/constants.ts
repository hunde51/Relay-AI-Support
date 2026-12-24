/** Mirrors backend/app/core/identity.py and organization_service.py. */
export const PASSWORD_MIN_LENGTH = 8;
/** bcrypt input limit is 72 bytes; the server checks bytes, this caps characters. */
export const PASSWORD_MAX_LENGTH = 72;
export const NAME_MAX_LENGTH = 100;
export const ORG_NAME_MAX_LENGTH = 100;
export const EMAIL_MAX_LENGTH = 254;

export const PASSWORD_HINT = `Use at least ${PASSWORD_MIN_LENGTH} characters.`;
export const PASSWORD_PLACEHOLDER = `At least ${PASSWORD_MIN_LENGTH} characters`;
export const PASSWORD_TOO_SHORT = `Password must be at least ${PASSWORD_MIN_LENGTH} characters.`;
