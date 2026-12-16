import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GuiInteractionInbox } from "../../../src/features/gui-preview/GuiInteractionInbox";

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  decide: vi.fn(),
  toast: vi.fn(),
}));

vi.mock("../../../src/features/gui-preview/api", () => ({
  guiInteractionsApi: {
    list: mocks.list,
    decide: mocks.decide,
  },
}));

vi.mock("../../../src/components/Toast", () => ({
  useToast: () => mocks.toast,
}));

const request = {
  id: "request-1",
  job_id: "job-1",
  device_id: "device-1",
  session_id: "session-1",
  capture_id: "capture-1",
  ui_signature: "a".repeat(64),
  reason: "unfamiliar_ui",
  installer_identity: { filename: "setup.exe", sha256: "b".repeat(64) },
  snapshot: {
    window_title: "Setup",
    component_tree: {
      type: "Window",
      children: [
        { control_id: "root/0", type: "Button", text: "Next", enabled: true },
        { control_id: "root/1", type: "CheckBox", text: "Desktop shortcut", selection_state: "unchecked", enabled: true },
        { control_id: "root/2", type: "RadioButton", text: "All users", selection_state: "not selected", enabled: true },
      ],
    },
  },
  status: "PENDING",
  created_at: "2025-01-01T00:00:00Z",
  expires_at: "2025-01-01T00:10:00Z",
  answered_at: null,
};

describe("GUI interaction inbox", () => {
  afterEach(cleanup);

  beforeEach(() => {
    vi.clearAllMocks();
    mocks.list.mockResolvedValue({ items: [request] });
    mocks.decide.mockResolvedValue({ ...request, status: "RESPONDED", dispatched: true });
  });

  it("submits only selected controls in captured order", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <GuiInteractionInbox />
      </QueryClientProvider>,
    );

    await user.click(await screen.findByRole("checkbox", { name: /Desktop shortcut/ }));
    await user.click(screen.getByRole("radio", { name: /All users/ }));
    await user.click(screen.getByRole("button", { name: "Approve selected actions" }));

    await waitFor(() => expect(mocks.decide).toHaveBeenCalledTimes(1));
    const [requestId, decision] = mocks.decide.mock.calls[0];
    expect(requestId).toBe("request-1");
    expect(decision.interaction_sequence.map((item: { sequence: number; control_id: string; action: string; desired_state?: string }) => ({
      sequence: item.sequence,
      control_id: item.control_id,
      action: item.action,
      desired_state: item.desired_state,
    }))).toEqual([
      { sequence: 1, control_id: "root/1", action: "set_state", desired_state: "checked" },
      { sequence: 2, control_id: "root/2", action: "select", desired_state: "selected" },
    ]);
    expect(decision.expected_transition).toBe(false);
    expect(decision.status).toBe("approved");
  });

  it("submits a selected button and state change without inactive controls", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <GuiInteractionInbox />
      </QueryClientProvider>,
    );

    await screen.findByRole("checkbox", { name: /Desktop shortcut/ });
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("checkbox", { name: /Desktop shortcut/ }));

    await user.click(screen.getByRole("button", { name: "Approve selected actions" }));

    await waitFor(() => expect(mocks.decide).toHaveBeenCalledTimes(1));
    const [, decision] = mocks.decide.mock.calls[0];
    expect(decision.interaction_sequence.map((item: { sequence: number; control_id: string; action: string }) => ({
      sequence: item.sequence,
      control_id: item.control_id,
      action: item.action,
    }))).toEqual([
      { sequence: 1, control_id: "root/0", action: "click" },
      { sequence: 2, control_id: "root/1", action: "set_state" },
    ]);
    expect(decision.expected_transition).toBe(true);
  });

  it("shows captured values in edit fields regardless of password metadata", async () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const requestWithFields = {
      ...request,
      snapshot: {
        ...request.snapshot,
        component_tree: {
          ...request.snapshot.component_tree,
          children: [
            ...request.snapshot.component_tree.children,
            {
              control_id: "root/3",
              type: "Edit",
              automation_id: "Username",
              is_password: false,
              text: "captured-username",
              value: "",
              enabled: true,
            },
            {
              control_id: "root/4",
              type: "Edit",
              automation_id: "Password",
              is_password: true,
              value: "captured-password-value",
              enabled: true,
            },
            {
              control_id: "root/5",
              type: "Edit",
              value: "captured-unclassified-value",
              enabled: true,
            },
          ],
        },
      },
    };
    mocks.list.mockResolvedValue({ items: [requestWithFields] });
    render(
      <QueryClientProvider client={queryClient}>
        <GuiInteractionInbox />
      </QueryClientProvider>,
    );

    const username = await screen.findByLabelText("Username");
    const password = screen.getByLabelText("Password");
    const unknown = screen.getByLabelText("Text field 3");
    expect(username).toHaveProperty("value", "captured-username");
    expect(username).toHaveProperty("type", "text");
    expect(password).toHaveProperty("type", "text");
    expect(password).toHaveProperty("value", "captured-password-value");
    expect(unknown).toHaveProperty("type", "text");
    expect(unknown).toHaveProperty("value", "captured-unclassified-value");
  });

  it("uses adjacent installer text as labels for edit fields", async () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const requestWithLabeledFields = {
      ...request,
      snapshot: {
        ...request.snapshot,
        component_tree: {
          ...request.snapshot.component_tree,
          children: [
            ...request.snapshot.component_tree.children,
            {
              control_id: "root/3",
              type: "Custom",
              children: [
                { control_id: "root/3/0", type: "Text", text: "Password" },
                { control_id: "root/3/1", type: "Edit", enabled: true },
                { control_id: "root/3/2", type: "Text", text: "Retype password" },
                { control_id: "root/3/3", type: "Edit", enabled: true },
              ],
            },
          ],
        },
      },
    };
    mocks.list.mockResolvedValue({ items: [requestWithLabeledFields] });
    render(
      <QueryClientProvider client={queryClient}>
        <GuiInteractionInbox />
      </QueryClientProvider>,
    );

    expect(await screen.findByLabelText("Password")).toBeTruthy();
    expect(screen.getByLabelText("Retype password")).toBeTruthy();
  });

  it("submits text entered into multiple fields together with the selected Next action", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const requestWithFields = {
      ...request,
      snapshot: {
        ...request.snapshot,
        component_tree: {
          ...request.snapshot.component_tree,
          children: [
            ...request.snapshot.component_tree.children,
            {
              control_id: "root/3",
              type: "Edit",
              automation_id: "Username",
              is_password: false,
              enabled: true,
            },
            {
              control_id: "root/4",
              type: "Edit",
              automation_id: "Install path",
              is_password: false,
              enabled: true,
            },
          ],
        },
      },
    };
    mocks.list.mockResolvedValue({ items: [requestWithFields] });
    render(
      <QueryClientProvider client={queryClient}>
        <GuiInteractionInbox />
      </QueryClientProvider>,
    );

    await user.type(await screen.findByLabelText("Username"), "lab-user");
    await user.type(screen.getByLabelText("Install path"), "C:\\Apps\\Lab");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("button", { name: "Approve selected actions" }));

    await waitFor(() => expect(mocks.decide).toHaveBeenCalledTimes(1));
    const [, decision] = mocks.decide.mock.calls[0];
    expect(decision.interaction_sequence
      .filter((item: { action: string }) => item.action === "set_text")
      .map((item: { control_id: string; text_value: string }) => ({
        control_id: item.control_id,
        text_value: item.text_value,
      }))).toEqual([
      { control_id: "root/3", text_value: "lab-user" },
      { control_id: "root/4", text_value: "C:\\Apps\\Lab" },
    ]);
    expect(decision.interaction_sequence.some(
      (item: { control_id: string; action: string }) =>
        item.control_id === "root/0" && item.action === "click",
    )).toBe(true);
  });
});
