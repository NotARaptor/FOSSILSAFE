import ScheduleFormModal, { EditableSchedule } from "@/components/schedules/ScheduleFormModal"

interface EditScheduleModalProps {
    isOpen: boolean
    onClose: () => void
    onSuccess: () => void
    schedule: EditableSchedule | null
}

export default function EditScheduleModal({ isOpen, onClose, onSuccess, schedule }: EditScheduleModalProps) {
    return (
        <ScheduleFormModal
            mode="edit"
            isOpen={isOpen}
            onClose={onClose}
            onSuccess={onSuccess}
            schedule={schedule}
        />
    )
}
