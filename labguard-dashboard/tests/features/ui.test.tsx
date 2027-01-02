import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { QueryError } from "../../src/components/ui";
import { ApiError } from "../../src/lib/api";

describe("QueryError", () => {
  it("shows API URL guidance only for network errors", () => {
    const { rerender } = render(
      <QueryError error={new ApiError("WinGet reported a discovery command failure.", 503, "winget_command_failed")} />,
    );

    expect(screen.getByText("WinGet reported a discovery command failure.")).toBeTruthy();
    expect(screen.queryByText("Check the API base URL and server connection.")).toBeNull();

    rerender(<QueryError error={new ApiError("Could not reach the LabGuard server.", 0, "network_error")} />);

    expect(screen.getByText("Check the API base URL and server connection.")).toBeTruthy();
  });
});
