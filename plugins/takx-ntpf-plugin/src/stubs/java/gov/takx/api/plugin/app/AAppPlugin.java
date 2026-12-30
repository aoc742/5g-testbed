package gov.takx.api.plugin.app;

import jakarta.inject.Inject;

public abstract class AAppPlugin implements IAppPlugin {

    @Inject
    protected IAppPluginDelegate delegate;

    protected AAppPlugin() {
    }

    protected AAppPlugin(IAppPluginDelegate delegate) {
        this.delegate = delegate;
    }

    @Override
    public IAppPluginDelegate getDelegate() {
        return delegate;
    }

    @Override
    public void setDelegate(IAppPluginDelegate delegate) {
        this.delegate = delegate;
    }
}
