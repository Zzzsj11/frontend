<script setup lang="ts">
import { computed, useId } from 'vue'
import {
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectItemIndicator,
  SelectItemText,
  SelectLabel,
  SelectPortal,
  SelectRoot,
  SelectTrigger,
  SelectValue,
  SelectViewport,
} from 'reka-ui'
import AppIcon from '../AppIcon.vue'
import SelectChevron from './SelectChevron.vue'
const props = withDefaults(
  defineProps<{
    modelValue: string
    groups: Array<{
      label: string
      items: Array<{ value: string; label: string; disabled?: boolean }>
    }>
    icon?: 'movie' | 'image' | null
    placeholder?: string
    triggerAttrs?: Record<string, unknown>
    name?: string
    required?: boolean
    label?: string
    ariaLabel?: string
    disabled?: boolean
    id?: string
    compact?: boolean
  }>(),
  {
    name: undefined,
    icon: 'movie',
    label: '',
    ariaLabel: '',
    disabled: false,
    id: '',
    compact: false,
    placeholder: '请选择',
    triggerAttrs: () => ({}),
  },
)
const emit = defineEmits<{ 'update:modelValue': [value: string] }>()
const generatedId = useId()
const selectId = computed(() => props.id || generatedId)
const selectedLabel = computed(
  () =>
    props.groups.flatMap((group) => group.items).find((item) => item.value === props.modelValue)
      ?.label ?? props.placeholder,
)
const updateModel = (value: unknown) => {
  if (typeof value === 'string') emit('update:modelValue', value)
}
</script>

<template>
  <div class="generation-model-field" :class="{ compact }" @click.stop>
    <label v-if="label" class="generation-model-label" :for="selectId">{{ label }}</label>
    <SelectRoot
      :model-value="modelValue"
      :name="name"
      :required="required"
      :disabled="disabled || !groups.length"
      @update:model-value="updateModel"
    >
      <SelectTrigger
        v-bind="triggerAttrs"
        :id="selectId"
        class="generation-model-trigger"
        :aria-label="ariaLabel || undefined"
      >
        <AppIcon v-if="icon" :name="icon" :size="compact ? 14 : 16" />
        <SelectValue class="generation-model-value">{{ selectedLabel }}</SelectValue>
        <SelectChevron />
      </SelectTrigger>
      <SelectPortal>
        <SelectContent
          class="generation-model-menu"
          position="popper"
          :side-offset="6"
          align="start"
          @click.stop
        >
          <SelectViewport class="generation-model-viewport">
            <SelectGroup v-for="group in groups" :key="group.label" class="generation-model-group">
              <SelectLabel v-if="group.label" class="generation-model-group-label">{{
                group.label
              }}</SelectLabel>
              <SelectItem
                v-for="item in group.items"
                :key="item.value"
                class="generation-model-item"
                :value="item.value"
                :disabled="item.disabled"
              >
                <SelectItemIndicator class="generation-model-check" aria-hidden="true"
                  >✓</SelectItemIndicator
                >
                <SelectItemText class="generation-model-item-text">{{ item.label }}</SelectItemText>
              </SelectItem>
            </SelectGroup>
          </SelectViewport>
        </SelectContent>
      </SelectPortal>
    </SelectRoot>
    <slot name="after" />
  </div>
</template>

<style scoped>
.generation-model-field {
  min-width: 0;
  width: 100%;
}
.generation-model-trigger .app-icon {
  flex: none;
  color: var(--primary);
}
.compact .generation-model-trigger {
  min-height: 42px;
  padding: 7px 10px;
  font-size: var(--font-sm);
}
</style>
