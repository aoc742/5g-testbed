package gov.takx.api.plugin.app;

import gov.tak.api.comms.commo.ICotEventSender;
import gov.takx.api.globe.IGlobeManager;
import gov.takx.api.shapes.IShapeService;
import gov.takx.api.ui.IUISpaceManager;
import jakarta.annotation.Nullable;

public interface IAppPluginDelegate {
    IUISpaceManager getUISpaceManager();

    IGlobeManager getGlobeManager();

    IShapeService getShapeService();

    @Nullable
    ICotEventSender getCotEventSender();
}
