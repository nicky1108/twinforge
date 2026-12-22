import { useState } from "react";
import CLIConnectorCard, { AdvancedConfig } from "./CLIConnectorCard";
import { ConnectorIcon } from "./ConnectorIcon";
import ConnectorRuleCard, {
  type ConnectorEditorProps,
} from "./ConnectorRuleCard";
import { displayName, Modal } from "./ui";

export function ConnectorConfigModal({
  onClose,
  ...props
}: ConnectorEditorProps & { onClose: () => void }) {
  const { connector, editor, refresh } = props;
  const [saving, setSaving] = useState(false);
  const simulator = connector.id === "simulator";
  const title =
    (simulator ? "规则配置 · " : "配置 · ") + displayName(connector.id);
  return (
    <>
      <Modal
        title={title}
        icon={<ConnectorIcon connectorId={connector.id} />}
        onClose={() => {
          if (!saving) onClose();
        }}
      >
        <div className="connector-config-modal">
          {!simulator && connector.cli && (
            <CLIConnectorCard
              connector={connector}
              status={connector.cli}
              refresh={refresh}
              embedded
              hideAdvanced
            />
          )}
          <ConnectorRuleCard
            {...props}
            embedded
            hideRawConfig
            onSavingChange={setSaving}
          >
            <AdvancedConfig
              className="connector-config-raw"
              config={connector.config}
              platform={simulator ? undefined : connector.cli?.platform}
            />
          </ConnectorRuleCard>
        </div>
      </Modal>
      {editor.modal}
    </>
  );
}
