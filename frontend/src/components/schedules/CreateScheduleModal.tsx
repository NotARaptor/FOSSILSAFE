import ScheduleFormModal from "@/components/schedules/ScheduleFormModal"

interface CreateScheduleModalProps {
    isOpen: boolean
    onClose: () => void
    onSuccess: () => void
}

export default function CreateScheduleModal({ isOpen, onClose, onSuccess }: CreateScheduleModalProps) {
    return (
        <ScheduleFormModal
            mode="create"
            isOpen={isOpen}
            onClose={onClose}
            onSuccess={onSuccess}
        />
    )
}
