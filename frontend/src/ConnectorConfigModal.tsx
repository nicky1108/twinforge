import { useState } from "react";
import { ArrowDown, Filter } from "lucide-react";
import CLIConnectorCard, { AdvancedConfig } from "./CLIConnectorCard";
import { ConnectorIcon } from "./ConnectorIcon";
import ConnectorRuleCard, {
  type ConnectorEditorProps,
  filterSummary,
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
          <button
            type="button"
            className="filter-jump"
            onClick={() => {
              const field = document.getElementById(
                "message-filter-" + connector.id,
              );
              field?.focus({ preventScroll: true });
              field?.scrollIntoView({ block: "start" });
            }}
          >
            <Filter />
            消息过滤
            <span>
              {filterSummary(connector.reply_policy.message_filter).label}
            </span>
            <ArrowDown />
          </button>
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
