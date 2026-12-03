"use client";

import * as React from "react";
import { Check, Clock, ShieldCheck, ShieldX, X } from "lucide-react";
import { Badge, type BadgeProps } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import type {
  ApprovalItem,
  ApprovalQueueProps,
  ApprovalStatus,
  RiskLevel,
} from "@/lib/types";
import { formatConfidence, formatTimestamp } from "@/lib/utils";

function getRiskBadgeVariant(risk: RiskLevel): BadgeProps["variant"] {
  switch (risk) {
    case "high":
      return "destructive";
    case "medium":
      return "warning";
    case "low":
    default:
      return "success";
  }
}

function getStatusBadgeVariant(status: ApprovalStatus): BadgeProps["variant"] {
  switch (status) {
    case "approved":
    case "auto_approved":
    case "executed":
      return "success";
    case "denied":
    case "expired":
      return "destructive";
    case "pending":
    default:
      return "warning";
  }
}

interface ArrivalRecord {
  receivedAtMs: number;
  baseRemaining: number;
}

function computeRemainingSeconds(
  item: ApprovalItem,
  nowMs: number,
  arrival?: ArrivalRecord
): number {
  if (item.status !== "pending") {
    return 0;
  }

  const expiresMs = Date.parse(item.expires_at);
  const hasValidExpires = !Number.isNaN(expiresMs);
  const referenceMs = arrival?.receivedAtMs ?? nowMs;

  if (
    typeof item.remaining_seconds === "number" &&
    Number.isFinite(item.remaining_seconds) &&
    (!hasValidExpires || (expiresMs <= referenceMs && item.remaining_seconds > 0))
  ) {
    const baseRemaining = arrival?.baseRemaining ?? item.remaining_seconds;
    const elapsedSec = Math.max(0, (nowMs - referenceMs) / 1000);
    return Math.max(0, Math.ceil(baseRemaining - elapsedSec));
  }

  if (hasValidExpires) {
    return Math.max(0, Math.ceil((expiresMs - nowMs) / 1000));
  }

  return 0;
}

export function ApprovalQueue({
  approvals,
  judgeMode,
  pendingActionId,
  onApprove,
  onDeny,
}: ApprovalQueueProps) {
  const arrivalMapRef = React.useRef<Map<string, ArrivalRecord>>(new Map());
  const [nowMs, setNowMs] = React.useState<number>(() => Date.now());

  const currentWallMs = Date.now();
  const effectiveNowMs = Math.max(nowMs, currentWallMs);

  for (const item of approvals) {
    if (
      item.status === "pending" &&
      typeof item.remaining_seconds === "number" &&
      Number.isFinite(item.remaining_seconds)
    ) {
      const existing = arrivalMapRef.current.get(item.id);
      if (!existing || existing.baseRemaining !== item.remaining_seconds) {
        arrivalMapRef.current.set(item.id, {
          receivedAtMs: currentWallMs,
          baseRemaining: item.remaining_seconds,
        });
      }
    }
  }

  React.useEffect(() => {
    const pendingIds = new Set(
      approvals
        .filter((item) => item.status === "pending")
        .map((item) => item.id)
    );
    for (const key of arrivalMapRef.current.keys()) {
      if (!pendingIds.has(key)) {
        arrivalMapRef.current.delete(key);
      }
    }

    if (pendingIds.size === 0) {
      return;
    }

    setNowMs(Date.now());
    const timer = setInterval(() => {
      setNowMs(Date.now());
    }, 1000);

    return () => {
      clearInterval(timer);
    };
  }, [approvals]);

  const pendingCount = approvals.filter((item) => item.status === "pending").length;

  return (
    <Card data-testid="approval-queue-card">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2">
              <Clock className="h-4 w-4 text-warning" />
              Risk-Classed Approval Queue
            </CardTitle>
            <CardDescription>
              Medium/high-risk actions awaiting operator confirmation before safe-default timeout.
            </CardDescription>
          </div>
          <div className="flex items-center gap-2">
            <Badge variant={pendingCount > 0 ? "warning" : "outline"}>
              {pendingCount} pending
            </Badge>
            {judgeMode && <Badge variant="secondary">Read-Only</Badge>}
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {approvals.length === 0 ? (
          <div className="rounded-lg border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
            No approval items in queue.
          </div>
        ) : (
          approvals.map((item) => {
            const remainingSeconds = computeRemainingSeconds(
              item,
              effectiveNowMs,
              arrivalMapRef.current.get(item.id)
            );
            const isPending = item.status === "pending";
            const isBusy = pendingActionId === item.id;

            return (
              <div
                key={item.id}
                data-testid={`approval-item-${item.id}`}
                className="rounded-lg border border-border bg-background/60 p-4"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge
                      variant={getRiskBadgeVariant(item.risk_level)}
                      data-testid={`approval-risk-${item.id}`}
                      className="uppercase"
                    >
                      {item.risk_level} risk
                    </Badge>
                    <Badge
                      variant={getStatusBadgeVariant(item.status)}
                      className="font-mono"
                    >
                      {item.status}
                    </Badge>
                    {item.policy_validated ? (
                      <Badge variant="success" className="gap-1">
                        <ShieldCheck className="h-3 w-3" />
                        Policy Validated
                      </Badge>
                    ) : (
                      <Badge variant="destructive" className="gap-1">
                        <ShieldX className="h-3 w-3" />
                        Policy Rejected
                      </Badge>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    {isPending && (
                      <Badge
                        variant={remainingSeconds <= 5 ? "destructive" : "warning"}
                        data-testid={`approval-countdown-${item.id}`}
                        className="font-mono tabular-nums"
                      >
                        {remainingSeconds}s remaining
                      </Badge>
                    )}
                    <span className="text-xs text-muted-foreground">
                      {formatTimestamp(item.created_at)}
                    </span>
                  </div>
                </div>

                <div className="mt-3 flex flex-wrap items-baseline gap-x-4 gap-y-1">
                  <div className="text-sm font-semibold text-foreground">
                    Action:{" "}
                    <span className="font-mono text-primary">{item.action}</span>
                    {(item.target_load_name || item.target_load_id) && (
                      <span className="ml-1.5 font-mono text-xs text-muted-foreground">
                        ({item.target_load_name ?? item.target_load_id}
                        {item.target_load_name && item.target_load_id
                          ? ` · ${item.target_load_id}`
                          : ""}
                        )
                      </span>
                    )}
                  </div>
                  {item.diagnosis && (
                    <div className="text-xs text-muted-foreground">
                      Diagnosis:{" "}
                      <span className="font-mono font-medium text-foreground">
                        {item.diagnosis}
                      </span>
                      {item.confidence != null && (
                        <span className="ml-1">
                          ({formatConfidence(item.confidence)})
                        </span>
                      )}
                    </div>
                  )}
                </div>

                <p className="mt-1.5 text-sm text-muted-foreground">{item.reason}</p>

                {item.policy_note && (
                  <p className="mt-1 text-xs text-muted-foreground">
                    Policy note: {item.policy_note}
                  </p>
                )}

                <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-md border border-border/70 bg-muted/30 px-3 py-2 text-xs">
                  <div>
                    <span className="text-muted-foreground">Safe default on timeout: </span>
                    <span
                      className="font-mono font-semibold text-foreground"
                      data-testid={`approval-safe-default-${item.id}`}
                    >
                      {item.safe_default_action}
                    </span>
                  </div>

                  {!judgeMode && isPending && (
                    <div className="flex items-center gap-2">
                      <Button
                        type="button"
                        size="sm"
                        variant="default"
                        disabled={isBusy}
                        data-testid={`approve-btn-${item.id}`}
                        onClick={() => onApprove?.(item.id)}
                      >
                        <Check className="h-3.5 w-3.5" />
                        Approve
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="destructive"
                        disabled={isBusy}
                        data-testid={`deny-btn-${item.id}`}
                        onClick={() => onDeny?.(item.id)}
                      >
                        <X className="h-3.5 w-3.5" />
                        Deny
                      </Button>
                    </div>
                  )}
                </div>
              </div>
            );
          })
        )}
      </CardContent>
    </Card>
  );
}
