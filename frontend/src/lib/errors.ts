interface ErrorWithResponse {
  message?: string;
  response?: {
    status?: number;
    data?: {
      error?: string;
      message?: string;
      detail?: string;
    };
  };
}

export function getErrorMessage(error: unknown, fallback = 'An unexpected error occurred'): string {
  if (typeof error === 'string' && error.trim()) {
    return error;
  }
  if (error && typeof error === 'object') {
    const candidate = error as ErrorWithResponse;
    const apiMsg =
      candidate.response?.data?.error ||
      candidate.response?.data?.message ||
      candidate.response?.data?.detail;
    if (typeof apiMsg === 'string' && apiMsg.trim()) {
      return apiMsg;
    }
    if (typeof candidate.message === 'string' && candidate.message.trim()) {
      return candidate.message;
    }
  }
  return fallback;
}

export function getErrorStatus(error: unknown): number | undefined {
  if (error && typeof error === 'object') {
    const status = (error as ErrorWithResponse).response?.status;
    if (typeof status === 'number') {
      return status;
    }
  }
  return undefined;
}
