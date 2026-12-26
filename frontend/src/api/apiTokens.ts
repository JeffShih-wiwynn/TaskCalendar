import { AuthError, getAuthHeaders } from "./auth";
import { API_ROUTES, readDefaultErrorMessage, requestJson } from "./base";

export type ApiTokenScope = "tasks:read" | "tasks:write" | "tasks:delete";

export type ApiToken = {
    id: string;
    name: string;
    token_prefix: string;
    scopes: ApiTokenScope[];
    expires_at: string | null;
    last_used_at: string | null;
    revoked_at: string | null;
    created_at: string;
};

export type ApiTokenCreated = ApiToken & {
    token: string;
};

export type CreateApiTokenInput = {
    name: string;
    scopes: ApiTokenScope[];
    expires_in_days?: number | null;
};

export async function listApiTokens(): Promise<ApiToken[]> {
    return request<ApiToken[]>(API_ROUTES.apiTokens.root);
}

export async function createApiToken(
    input: CreateApiTokenInput,
): Promise<ApiTokenCreated> {
    return request<ApiTokenCreated>(API_ROUTES.apiTokens.root, {
        method: "POST",
        body: JSON.stringify(input),
    });
}

export async function revokeApiToken(tokenId: string): Promise<void> {
    return request<void>(API_ROUTES.apiTokens.item(tokenId), {
        method: "DELETE",
    });
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
    return requestJson<T>(
        path,
        {
            ...init,
            headers: {
                ...getAuthHeaders(),
                ...init?.headers,
            },
        },
        {
            createUnauthorizedError: (message) => new AuthError(message),
            readErrorMessage: readDefaultErrorMessage,
            notifyUnauthorized: true,
        },
    );
}
