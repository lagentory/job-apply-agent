import { Link } from "@tanstack/react-router";
import { Empty } from "@/components/ui";

export function NotFound() {
  return (
    <Empty>
      This page doesn't exist. <Link to="/">Back to Today</Link>
    </Empty>
  );
}
