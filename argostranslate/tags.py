from __future__ import annotations

from argostranslate.translate import ITranslation
from argostranslate.utils import info

"""
import argostranslate
from argostranslate.tags import translate_tags, Tag
from argostranslate import translate

installed_languages = translate.get_installed_languages()
translation = installed_languages[0].get_translation(installed_languages[1])

t = Tag(['I went to ', Tag(['Paris']), ' last summer.'])

translated_tags = translate_tags(translation, t)
for translated_tag in translated_tags.children:
    print(str(translated_tag))
"""


class ITag:
    """Represents a tag tree

    Attributes:
        children: List of ITags and strs representing
                the children of the tag (empty list if no children)
        translateable: If translateable is False then a tag and its children
                should not be translated
    """

    children: list[ITag | str]
    translateable: bool

    def text(self) -> str:
        """The combined text of all of the children

        Returns:
            Combined text
        """
        raise NotImplementedError()

    def __str__(self) -> str:
        return f'{str(type(self))} "{str(self.children)}"'


class Tag(ITag):
    def __init__(self, children: list[ITag | str], translateable: bool = True):
        self.children = children
        self.translateable = translateable

    def text(self) -> str:
        return "".join(
            [
                (child.text() if not isinstance(child, str) else child)
                for child in self.children
            ]
        )


def depth(tag: ITag | str) -> int:
    """Returns the depth of an ITag or str.

    A str has depth 0, ITag([]) has depth 0, ITag(['str']) has depth 1.

    Args:
        tag: The ITag or string to get the depth of.
    """
    if isinstance(tag, str):
        return 0
    if len(tag.children) == 0:
        return 0
    return 1 + max(depth(t) for t in tag.children)


def translate_preserve_formatting(
    underlying_translation: ITranslation, input_text: str
) -> str:
    """Translates but preserves a space if it exists on either end of translation.
    Args:
        underlying_translation : The translation to apply
        input_text: The text to translate
    Returns:
        The translated text
    """
    translated_text = underlying_translation.translate(input_text)
    if len(input_text) > 0:
        if input_text[0] == " " and not (
            len(translated_text) > 0 and translated_text[0] == " "
        ):
            translated_text = " " + translated_text
        if input_text[-1] == " " and not (
            len(translated_text) > 0 and translated_text[-1] == " "
        ):
            translated_text = translated_text + " "
    return translated_text


def inject_tags_inference(
    underlying_translation: ITranslation, tag: ITag
) -> ITag | None:
    """Returns translated tag tree with injection tags, None if not possible

    tag is only modified in place if tag injection is successful.

    Args:
        underlying_translation: The translation to apply to the tags.
        tag: A depth=2 tag tree to attempt injection on.

    Returns:
        A translated version of tag, None if not possible to tag inject
    """
    MAX_SEQUENCE_LENGTH = 200

    text = tag.text()
    if len(text) > MAX_SEQUENCE_LENGTH:
        return None

    # Only inject text-only child tags. Protected and empty nested tags must
    # retain their structure and take the recursive translation path.
    for child in tag.children:
        if type(child) is not str and (
            not child.translateable
            or depth(child) != 1
            or not child.text()
            or any(type(grandchild) is not str for grandchild in child.children)
        ):
            return None

    translated_text = translate_preserve_formatting(underlying_translation, text)

    class InjectionTag:
        """

        Attributes:
            text: The text of the tag
            tag: The depth 1 ITag it represents
            injection_index: The index in the outer translated string that
                    this tag can be injected into.
        """

        def __init__(self, text: str, tag: ITag):
            self.text = text
            self.tag = tag
            self.injection_index = -1

    injection_tags = []
    for child in tag.children:
        if not isinstance(child, str) and depth(child) == 1:
            translated = translate_preserve_formatting(
                underlying_translation, child.text()
            )
            if not translated:
                return None
            injection_tags.append(InjectionTag(translated, child))
        elif not isinstance(child, str):
            info("inject_tags_inference", "can't inject depth 0 ITag")
            return None

    for injection_tag in injection_tags:
        injection_index = translated_text.find(injection_tag.text)
        if injection_index != -1:
            injection_tag.injection_index = injection_index
        else:
            info(
                "inject_tags_inference",
                "injection text not found in translated text",
                translated_text,
                injection_tag.text,
            )
            return None

    # Check for overlap
    injection_tags.sort(key=lambda x: x.injection_index)
    for i in range(len(injection_tags) - 1):
        injection_tag = injection_tags[i]
        next_injection_tag = injection_tags[i + 1]
        if (
            injection_tag.injection_index + len(injection_tag.text)
            > next_injection_tag.injection_index
        ):
            info(
                "inject_tags_inference",
                "injection tags overlap",
                injection_tag,
                next_injection_tag,
            )
            return None

    to_return: list[ITag | str] = []
    i = 0
    for injection_tag in injection_tags:
        if i < injection_tag.injection_index:
            to_return.append(translated_text[i : injection_tag.injection_index])
        injection_tag.tag.children = [injection_tag.text]
        to_return.append(injection_tag.tag)
        i = injection_tag.injection_index + len(injection_tag.text)
    if i < len(translated_text):
        to_return.append(translated_text[i:])

    tag.children = to_return

    return tag


def translate_tags(underlying_translation: ITranslation, tag: ITag | str) -> ITag | str:
    """Translate an ITag or str

    Recursively takes either an ITag or a str, modifies it in place, and returns the translated tag tree

    Args:
        underlying_translation: The translation to apply
        tag: The tag tree to translate

    Returns:
        The translated tag tree
    """
    if isinstance(tag, str):
        return translate_preserve_formatting(underlying_translation, tag)
    elif tag.translateable is False:
        return tag
    elif depth(tag) == 2:
        tag_injection = inject_tags_inference(underlying_translation, tag)
        if tag_injection is not None:
            info("translate_tags", "tag injection successful")
            return tag_injection

    tag.children = [
        translate_tags(underlying_translation, child) for child in tag.children
    ]

    return tag
