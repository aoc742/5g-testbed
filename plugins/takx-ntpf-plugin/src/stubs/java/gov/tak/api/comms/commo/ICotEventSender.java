package gov.tak.api.comms.commo;

import gov.tak.api.cot.event.CotEvent;
import java.util.Collection;

public interface ICotEventSender {
    void broadcastEvent(CotEvent event);

    void sendEvent(CotEvent event, Collection<String> contactUids);
}
