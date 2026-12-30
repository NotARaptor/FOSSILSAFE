"""
SNMP Trap notification provider.
"""
import asyncio
import concurrent.futures
from typing import Dict, Any, Tuple, Optional
from backend.notifications.base import NotificationProvider


def _run_async(coro):
    """Execute an async coroutine safely from synchronous notification threads."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class SnmpNotifier(NotificationProvider):
    """
    SNMP Trap notifier.
    Sends SNMP v2c traps to a configured manager.
    """

    # OID Definitions based on FOSSILSAFE-MIB
    ENTERPRISE_OID = '1.3.6.1.4.1.99999'
    EVENTS_OID = f'{ENTERPRISE_OID}.1'
    OBJECTS_OID = f'{ENTERPRISE_OID}.2'

    TRAP_OIDS = {
        'job_completed': f'{EVENTS_OID}.1',
        'job_failed': f'{EVENTS_OID}.2',
        'tape_needed': f'{EVENTS_OID}.3',
        'default': f'{EVENTS_OID}.99'
    }

    VAR_OIDS = {
        'message': f'{OBJECTS_OID}.1',
        'job_id': f'{OBJECTS_OID}.2'
    }

    def send(self, event_type: str, data: Dict[str, Any], allow_disabled: bool = False) -> Tuple[bool, Optional[str]]:
        """Send SNMP trap."""
        if not allow_disabled and not self.is_enabled():
            return False, "SNMP notifier is disabled"

        try:
            try:
                from pysnmp.hlapi.v3arch.asyncio import (
                    SnmpEngine, CommunityData, UdpTransportTarget, ContextData,
                    NotificationType, ObjectIdentity, OctetString, send_notification
                )
            except Exception as imp_err:
                return False, f"SNMP library unavailable: {imp_err}"

            target_ip = self.config.get('target_ip')
            target_port = int(self.config.get('target_port', 162))
            community = self.config.get('community', 'public')

            if not target_ip:
                return False, "Target IP not configured"

            # Determine Trap OID
            trap_oid = self.TRAP_OIDS.get(event_type, self.TRAP_OIDS['default'])

            # Prepare Variable Bindings
            message = self.format_event_message(event_type, data)
            job_id = str(data.get('job_id', ''))

            var_binds = [
                (ObjectIdentity(self.VAR_OIDS['message']), OctetString(message)),
            ]

            if job_id:
                var_binds.append((ObjectIdentity(self.VAR_OIDS['job_id']), OctetString(job_id)))

            async def _dispatch_trap():
                snmp_engine = SnmpEngine()
                try:
                    transport_target = await UdpTransportTarget.create((target_ip, target_port))
                    result = await send_notification(
                        snmp_engine,
                        CommunityData(community),
                        transport_target,
                        ContextData(),
                        'trap',
                        NotificationType(ObjectIdentity(trap_oid)).add_varbinds(*var_binds),
                    )
                    # Let asyncio flush queued UDP trap datagrams before closing the dispatcher.
                    await asyncio.sleep(0.01)
                    return result
                finally:
                    snmp_engine.close_dispatcher()

            errorIndication, errorStatus, _errorIndex, _resolved_binds = _run_async(_dispatch_trap())

            if errorIndication:
                return False, str(errorIndication)
            if errorStatus:
                return False, str(errorStatus)

            return True, None

        except Exception as e:
            return False, f"Failed to send SNMP trap: {str(e)}"

    def test_connection(self) -> Tuple[bool, str]:
        """Test SNMP configuration by sending a generic test trap."""
        try:
            try:
                from pysnmp.hlapi.v3arch.asyncio import (  # noqa: F401
                    SnmpEngine, CommunityData, UdpTransportTarget, ContextData,
                    NotificationType, ObjectIdentity, OctetString, send_notification
                )
            except Exception as imp_err:
                return False, f"SNMP library unavailable: {imp_err}"

            target_ip = self.config.get('target_ip')
            if not target_ip:
                return False, "Target IP not configured"

            success, error = self.send('default', {'status': 'Test Trap', 'message': 'FossilSafe SNMP Test'}, allow_disabled=True)

            if success:
                return True, "Test trap sent successfully"
            else:
                return False, f"Failed to send test trap: {error}"

        except Exception as e:
            return False, f"Test failed: {str(e)}"
