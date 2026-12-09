export const GatewayErrorReason = Object.freeze({
 AUTHENTICATION_REQUIRED: 'authentication_required',
 CONFLICT: 'conflict',
 REQUEST_FAILED: 'request_failed',
 TRANSPORT_UNAVAILABLE: 'transport_unavailable',
 TIMEOUT: 'timeout',
 INVALID_RESPONSE: 'invalid_response',
 INCOMPATIBLE_SERVER: 'incompatible_server',
});

export class GatewayError extends Error {
 constructor(reason, message) {
  super(message);
  this.name = 'GatewayError';
  this.reason = reason;
 }
}

/**
 * @typedef {import('../contracts/v3.d.ts').Snapshot} PanelSnapshot
 * @typedef {import('../contracts/v3.d.ts').RunCommand} RunCommand
 * @typedef {import('../contracts/v3.d.ts').SetModeCommand['mode']} Mode
 * @typedef {object} PanelGateway
 * @property {() => Promise<PanelSnapshot>} snapshot
 * @property {(requestId: string) => Promise<import('../contracts/v3.d.ts').RequestDetails>} requestDetails
 * @property {(command: RunCommand) => Promise<import('../contracts/v3.d.ts').Admission>} submitAction
 * @property {(target: {threadId: string, requestId: string, cancelKind: 'delete'|'stop'}) => Promise<import('../contracts/v3.d.ts').Cancellation>} cancelAction
 * @property {(target: import('../contracts/v3.d.ts').RecheckCommand) => Promise<import('../contracts/v3.d.ts').Reconciliation>} recheckAction
 * @property {(threadId: string) => Promise<unknown>} openChat
 * @property {(threadId: string, mode: Mode) => Promise<unknown>} setMode
 * @property {(threadId: string, pinned: boolean) => Promise<unknown>} setPinned
 * @property {(threadId: string) => Promise<unknown>} releasePause
 * @property {(threadId: string) => Promise<import('../contracts/v3.d.ts').QueueRetry>} retryPending
 * @property {(threadId: string) => Promise<import('../contracts/v3.d.ts').QueueClear>} clearPending
 * @property {(code: string) => Promise<unknown>} pair
 */
