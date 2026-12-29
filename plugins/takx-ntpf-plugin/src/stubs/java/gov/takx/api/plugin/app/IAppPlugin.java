package gov.takx.api.plugin.app;

import jakarta.annotation.Nullable;

public interface IAppPlugin {
    void start();

    void stop();

    @Nullable
    default String store() {
        return null;
    }

    default void restore(@Nullable String state) {
    }

    IAppPluginDelegate getDelegate();

    void setDelegate(IAppPluginDelegate delegate);
}
