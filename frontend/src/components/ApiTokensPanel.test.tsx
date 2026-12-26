import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiTokensPanel } from "./ApiTokensPanel";
import { createApiToken, listApiTokens, revokeApiToken } from "../api/apiTokens";

vi.mock("../api/apiTokens", () => ({
    listApiTokens: vi.fn(),
    createApiToken: vi.fn(),
    revokeApiToken: vi.fn(),
}));

afterEach(() => {
    vi.resetAllMocks();
});

it("creates a token with default read/write scopes, shows secret once, and revokes it", async () => {
    vi.mocked(listApiTokens).mockResolvedValue([]);
    vi.mocked(createApiToken).mockResolvedValue({
        id: "tok-1",
        name: "Codex Desktop",
        token_prefix: "tc_12345678",
        scopes: ["tasks:read", "tasks:write"],
        expires_at: null,
        last_used_at: null,
        revoked_at: null,
        created_at: "2026-12-26T09:00:00Z",
        token: "tc_12345678_secret_value",
    });
    vi.mocked(revokeApiToken).mockResolvedValue(undefined);

    await act(async () => {
        render(<ApiTokensPanel />);
    });

    expect(screen.getByText("No API tokens created yet.")).toBeInTheDocument();

    const nameInput = screen.getByPlaceholderText("Token name (e.g. Codex Desktop)");
    fireEvent.change(nameInput, { target: { value: "Codex Desktop" } });

    await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Create API Token" }));
    });

    expect(createApiToken).toHaveBeenCalledWith({
        name: "Codex Desktop",
        scopes: ["tasks:read", "tasks:write"],
        expires_in_days: 90,
    });
    expect(screen.getByText("tc_12345678_secret_value")).toBeInTheDocument();
    expect(screen.getByText("Codex Desktop")).toBeInTheDocument();

    await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Revoke Codex Desktop" }));
    });

    expect(revokeApiToken).toHaveBeenCalledWith("tok-1");
    expect(screen.queryByText("tc_12345678_secret_value")).not.toBeInTheDocument();
    expect(screen.getByText(/Revoked/)).toBeInTheDocument();
});

it("renders a Back button when onBack is provided", async () => {
    vi.mocked(listApiTokens).mockResolvedValue([]);
    const onBack = vi.fn();

    await act(async () => {
        render(<ApiTokensPanel onBack={onBack} />);
    });

    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(onBack).toHaveBeenCalledTimes(1);
});
