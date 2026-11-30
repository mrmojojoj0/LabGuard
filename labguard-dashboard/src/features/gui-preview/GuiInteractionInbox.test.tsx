import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GuiInteractionInbox } from "./GuiInteractionInbox";

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  decide: vi.fn(),
  toast: vi.fn(),
}));

vi.mock("./api", () => ({
  guiInteractionsApi: {
    list: mocks.list,
    decide: mocks.decide,
  },
}));

vi.mock("../../components/Toast", () => ({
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

  it("submits all captured controls in tree order with requested states", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <GuiInteractionInbox />
      </QueryClientProvider>,
    );

    await screen.findByText("Desktop shortcut");
    await user.selectOptions(screen.getByLabelText("CheckBox action 2"), "set_state");
    await user.selectOptions(screen.getByLabelText("Desired checkbox state 2"), "checked");
    await user.selectOptions(screen.getByLabelText("RadioButton action 3"), "select");
    await user.click(screen.getByRole("button", { name: "Approve selected actions" }));

    await waitFor(() => expect(mocks.decide).toHaveBeenCalledTimes(1));
    const [requestId, decision] = mocks.decide.mock.calls[0];
    expect(requestId).toBe("request-1");
    expect(decision.interaction_sequence.map((item: { control_id: string; action: string; desired_state?: string }) => ({
      control_id: item.control_id,
      action: item.action,
      desired_state: item.desired_state,
    }))).toEqual([
      { control_id: "root/0", action: "none", desired_state: undefined },
      { control_id: "root/1", action: "set_state", desired_state: "checked" },
      { control_id: "root/2", action: "select", desired_state: "selected" },
    ]);
    expect(decision.expected_transition).toBe(false);
    expect(decision.status).toBe("approved");
  });

  it("blocks actions after a button that may change the page", async () => {
    const user = (await import("@testing-library/user-event")).default.setup();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <GuiInteractionInbox />
      </QueryClientProvider>,
    );

    await screen.findByText("Desktop shortcut");
    await user.selectOptions(screen.getByLabelText("Button action 1"), "click");
    await user.selectOptions(screen.getByLabelText("CheckBox action 2"), "set_state");

    expect(screen.getByText(/must be the last selected action/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Approve selected actions" })).toHaveProperty("disabled", true);
    expect(mocks.decide).not.toHaveBeenCalled();
  });
});
