import { useEffect, useState, type FormEvent } from "react";
import {
    createApiToken,
    listApiTokens,
    revokeApiToken,
    type ApiToken,
    type ApiTokenCreated,
    type ApiTokenScope,
} from "../api/apiTokens";

const SCOPE_OPTIONS: {
    value: ApiTokenScope;
    label: string;
    description: string;
}[] = [
    {
        value: "tasks:read",
        label: "Read tasks & reminders",
        description: "View tasks, lists, daily briefs, and reminders",
    },
    {
        value: "tasks:write",
        label: "Create & edit tasks",
        description: "Create, reschedule, edit, and complete tasks",
    },
    {
        value: "tasks:delete",
        label: "Delete tasks",
        description: "Permanently remove tasks via API",
    },
];

const EXPIRY_OPTIONS: { value: string; label: string }[] = [
    { value: "", label: "Never expires" },
    { value: "30", label: "30 days" },
    { value: "90", label: "90 days" },
    { value: "365", label: "1 year" },
];

type ApiTokensPanelProps = {
    onBack?: () => void;
};

export function ApiTokensPanel({ onBack }: ApiTokensPanelProps) {
    const [tokens, setTokens] = useState<ApiToken[]>([]);
    const [isLoading, setIsLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);
    const [name, setName] = useState("");
    const [scopes, setScopes] = useState<ApiTokenScope[]>([
        "tasks:read",
        "tasks:write",
    ]);
    const [expiresInDays, setExpiresInDays] = useState("90");
    const [isCreating, setIsCreating] = useState(false);
    const [createdToken, setCreatedToken] = useState<ApiTokenCreated | null>(
        null,
    );
    const [copied, setCopied] = useState(false);
    const [revokingId, setRevokingId] = useState<string | null>(null);

    useEffect(() => {
        let active = true;
        setIsLoading(true);
        listApiTokens()
            .then((data) => {
                if (!active) return;
                setTokens(data);
                setError(null);
            })
            .catch((err: unknown) => {
                if (!active) return;
                setError(
                    err instanceof Error
                        ? err.message
                        : "Failed to load API tokens",
                );
            })
            .finally(() => {
                if (active) setIsLoading(false);
            });
        return () => {
            active = false;
        };
    }, []);

    function toggleScope(scope: ApiTokenScope) {
        setScopes((current) =>
            current.includes(scope)
                ? current.filter((item) => item !== scope)
                : [...current, scope],
        );
    }

    async function handleCreate(event: FormEvent) {
        event.preventDefault();
        const trimmedName = name.trim();
        if (!trimmedName) {
            setError("Token name is required.");
            return;
        }
        if (scopes.length === 0) {
            setError("Select at least one permission.");
            return;
        }

        setIsCreating(true);
        setError(null);
        setCopied(false);
        try {
            const parsedDays = expiresInDays
                ? Number.parseInt(expiresInDays, 10)
                : null;
            const created = await createApiToken({
                name: trimmedName,
                scopes,
                expires_in_days: parsedDays,
            });
            setCreatedToken(created);
            setTokens((current) => [created, ...current]);
            setName("");
        } catch (err: unknown) {
            setError(
                err instanceof Error
                    ? err.message
                    : "Failed to create API token",
            );
        } finally {
            setIsCreating(false);
        }
    }

    async function handleRevoke(tokenId: string) {
        setRevokingId(tokenId);
        setError(null);
        try {
            await revokeApiToken(tokenId);
            const revokedAt = new Date().toISOString();
            setTokens((current) =>
                current.map((item) =>
                    item.id === tokenId
                        ? { ...item, revoked_at: revokedAt }
                        : item,
                ),
            );
            if (createdToken?.id === tokenId) {
                setCreatedToken(null);
            }
        } catch (err: unknown) {
            setError(
                err instanceof Error
                    ? err.message
                    : "Failed to revoke API token",
            );
        } finally {
            setRevokingId(null);
        }
    }

    async function handleCopyToken() {
        if (!createdToken) return;
        try {
            await navigator.clipboard.writeText(createdToken.token);
            setCopied(true);
        } catch {
            setError(
                "Unable to copy token. Please select and copy it manually.",
            );
        }
    }

    return (
        <div
            className="task-form account-settings-form api-tokens-panel"
            aria-label="API Tokens"
        >
            <div className="account-settings-heading">
                <h3 className="working-hours-title">API Tokens</h3>
                <p className="muted api-tokens-subtitle">
                    Scoped tokens for Codex, Antigravity, and MCP integrations.
                </p>
            </div>

            {createdToken && (
                <div className="api-token-secret-card" role="status">
                    <div className="api-token-secret-header">
                        <span className="api-token-secret-title">
                            Copy your token now
                        </span>
                        <span className="api-token-secret-note">
                            Shown once
                        </span>
                    </div>
                    <code className="api-token-secret-value">
                        {createdToken.token}
                    </code>
                    <button
                        type="button"
                        className="settings-action-button settings-action-button-primary api-token-copy-button"
                        onClick={handleCopyToken}
                    >
                        {copied ? "Copied" : "Copy Token"}
                    </button>
                </div>
            )}

            <form className="api-tokens-card" onSubmit={handleCreate}>
                <div className="api-tokens-field">
                    <label
                        className="api-tokens-field-label"
                        htmlFor="api-token-name"
                    >
                        Token name
                    </label>
                    <input
                        id="api-token-name"
                        type="text"
                        value={name}
                        onChange={(event) => setName(event.target.value)}
                        placeholder="Token name (e.g. Codex Desktop)"
                        maxLength={120}
                    />
                </div>

                <div className="api-tokens-field">
                    <span className="api-tokens-field-label">Permissions</span>
                    <div className="api-token-scope-list">
                        {SCOPE_OPTIONS.map((option) => {
                            const checked = scopes.includes(option.value);
                            return (
                                <label
                                    key={option.value}
                                    className={`api-token-scope-option${
                                        checked
                                            ? " api-token-scope-option-selected"
                                            : ""
                                    }`}
                                >
                                    <input
                                        type="checkbox"
                                        className="api-token-scope-checkbox"
                                        checked={checked}
                                        onChange={() =>
                                            toggleScope(option.value)
                                        }
                                    />
                                    <span className="api-token-scope-copy">
                                        <span className="api-token-scope-header">
                                            <span className="api-token-scope-label">
                                                {option.label}
                                            </span>
                                            <code className="api-token-scope-badge">
                                                {option.value}
                                            </code>
                                        </span>
                                        <span className="api-token-scope-desc">
                                            {option.description}
                                        </span>
                                    </span>
                                </label>
                            );
                        })}
                    </div>
                </div>

                <div className="api-tokens-field">
                    <label
                        className="api-tokens-field-label"
                        htmlFor="api-token-expiration"
                    >
                        Expiration
                    </label>
                    <select
                        id="api-token-expiration"
                        value={expiresInDays}
                        onChange={(event) =>
                            setExpiresInDays(event.target.value)
                        }
                    >
                        {EXPIRY_OPTIONS.map((option) => (
                            <option key={option.value} value={option.value}>
                                {option.label}
                            </option>
                        ))}
                    </select>
                </div>

                <button
                    type="submit"
                    className="settings-action-button settings-action-button-primary"
                    disabled={isCreating}
                >
                    {isCreating ? "Creating..." : "Create API Token"}
                </button>
            </form>

            {error && <p className="form-error">{error}</p>}

            <section
                className="settings-list-section api-tokens-existing-section"
                aria-label="Existing API tokens"
            >
                <h4 className="settings-list-section-title">Your Tokens</h4>
                {isLoading ? (
                    <p className="muted api-tokens-empty">
                        Loading API tokens...
                    </p>
                ) : tokens.length === 0 ? (
                    <p className="muted api-tokens-empty">
                        No API tokens created yet.
                    </p>
                ) : (
                    <div className="admin-user-list">
                        {tokens.map((token) => {
                            const isRevoked = Boolean(token.revoked_at);
                            const isExpired =
                                !isRevoked &&
                                token.expires_at !== null &&
                                Date.parse(token.expires_at) <= Date.now();
                            const statusLabel = isRevoked
                                ? "Revoked"
                                : isExpired
                                  ? "Expired"
                                  : "Active";
                            const statusTone = isRevoked
                                ? "revoked"
                                : isExpired
                                  ? "expired"
                                  : "active";

                            return (
                                <div
                                    key={token.id}
                                    className="admin-user-row api-token-row"
                                >
                                    <div className="api-token-row-summary">
                                        <div className="api-token-row-top">
                                            <span className="admin-user-name">
                                                {token.name}
                                            </span>
                                            <span
                                                className={`api-token-status api-token-status-${statusTone}`}
                                            >
                                                {statusLabel}
                                            </span>
                                        </div>
                                        <div className="api-token-row-meta">
                                            <code className="api-token-prefix">
                                                {token.token_prefix}…
                                            </code>
                                            <span className="api-token-row-scopes">
                                                {token.scopes.join(" · ")}
                                            </span>
                                        </div>
                                    </div>
                                    {!isRevoked && (
                                        <button
                                            type="button"
                                            className="admin-user-delete-button admin-delete-button"
                                            aria-label={`Revoke ${token.name}`}
                                            disabled={revokingId === token.id}
                                            onClick={() =>
                                                handleRevoke(token.id)
                                            }
                                        >
                                            {revokingId === token.id
                                                ? "Revoking..."
                                                : "Revoke"}
                                        </button>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                )}
            </section>

            {onBack && (
                <button
                    type="button"
                    className="settings-action-button settings-action-button-neutral"
                    onClick={onBack}
                >
                    Back
                </button>
            )}
        </div>
    );
}
