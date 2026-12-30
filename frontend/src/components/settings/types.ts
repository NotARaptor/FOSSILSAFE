export interface ConfirmModalRequest {
    title: string
    message: string
    onConfirm: () => void | Promise<void>
    onCancel?: () => void
    variant: 'danger' | 'info' | 'warning'
    confirmText?: string
}

export type OpenConfirmFn = (config: ConfirmModalRequest) => void
